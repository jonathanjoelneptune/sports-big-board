"""Keep loopback listeners open across systemd restarts, including queued requests.

Use only the original supervisor's socket for the configured loopback endpoint.
Development and Android retain their normal standalone listener.
"""
import os
import signal
import socket
import threading


def _register(sock, address):
    # sd_notify's file descriptor protocol, with no systemd library dependency.
    if address.startswith('@'):
        address = '\0' + address[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as notify:
        notify.connect(address)
        socket.send_fds(notify, [b'FDSTORE=1\nFDNAME=sbb-http'], [sock.fileno()])


def listener(factory, address, handler):
    if os.environ.get('SBB_KEEP_LISTENER') != '1':
        return factory(address, handler)
    host, port = address
    if host != '127.0.0.1' or not port:
        raise RuntimeError("Handoff requires a fixed loopback listener")
    inherited = (os.environ.get('LISTEN_PID') == str(os.getpid())
                 and int(os.environ.get('LISTEN_FDS', 0)) > 0)
    service = factory(address, handler, bind_and_activate=False)
    service.request_queue_size = 256
    try:
        if inherited:
            if os.environ['LISTEN_FDS'] != '1' or os.getenv('LISTEN_FDNAMES') != 'sbb-http':
                raise RuntimeError('Unexpected systemd descriptors')
            sock = socket.socket(fileno=3)
            service.socket.close()
            service.socket = sock
            sock.set_inheritable(False)
            if (sock.family != socket.AF_INET or sock.type != socket.SOCK_STREAM or
                    not sock.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)
                    or sock.getsockname() != address):
                raise RuntimeError('Unexpected listener address or type')
            service.server_name, service.server_port = address
        else:
            service.server_bind()
            service.server_activate()
            _register(service.socket, os.environ['NOTIFY_SOCKET'])
        for key in ('LISTEN_PID', 'LISTEN_FDS', 'LISTEN_FDNAMES'):
            os.environ.pop(key, None)
        # ThreadingMixIn.server_close joins outstanding request threads. The
        # supervisor bounds draining with TimeoutStopSec for stuck clients.
        service.daemon_threads = False
        service.block_on_close = True
        print('[handoff] listener ' + ('inherited' if inherited else 'registered'), flush=True)
        return service
    except BaseException:
        service.server_close()
        raise


def serve(service):
    def stop(signum, frame):
        threading.Thread(target=service.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, stop)
    try:
        service.serve_forever(poll_interval=0.1)
    finally:
        service.server_close()
