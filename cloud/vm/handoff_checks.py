"""Prepare Caddy connection retries and measure both public TLS routes during release."""
import argparse
import concurrent.futures
from datetime import datetime
from zoneinfo import ZoneInfo
import http.client
import json
import os
from pathlib import Path
import re
import socket
import ssl
import subprocess
import time


def prepare(source):
    # Retain existing routes, headers, TLS and all unrelated configuration.
    for port in (8080, 8091):
        line = 'reverse_proxy 127.0.0.1:' + str(port)
        pattern = re.compile(r'^(\s*)' + re.escape(line) + r'[ \t]*$', re.M)
        def block(match):
            indent = match[1] + '    '
            return (match[1] + line + ' {\n' + indent + 'lb_try_duration 20s\n'
                    + indent + 'lb_try_interval 100ms\n' + match[1] + '}')
        if not re.search(r'^\s*' + re.escape(line) + r' \{\s+lb_try_duration 20s\s+lb_try_interval 100ms\s+\}', source, re.M):
            source, count = pattern.subn(block, source)
            if count != 1:
                raise ValueError('Expected a single known board proxy for port ' + str(port))
    return source


def blocked_writer(row):
    """Identify one wedged legacy response. Any missing evidence fails closed."""
    if (len(row) < 10 or row[1] != '0100007F:1F90' or row[3] != '01'
            or not row[2].startswith('0100007F:') or not Path('/run/sbb-standby-ready').is_file()):
        return None
    try:
        sent, received = (int(x, 16) for x in row[4].split(':'))
        if not sent or received or int(row[9]) <= 0:
            return None
        pid = subprocess.check_output(['systemctl', 'show', 'sports-big-board',
                                       '-p', 'MainPID', '--value'], text=True, timeout=3).strip()
        if not pid.isdigit() or int(pid) <= 0:
            return None
        for fd in Path('/proc', pid, 'fd').glob('*'):
            try:
                if os.readlink(fd) == 'socket:[' + row[9] + ']':
                    break
            except OSError:
                continue
        else:
            return None
        stats = subprocess.check_output(['ss', '-itnH', 'state', 'established', 'sport', '=', ':8080'],
                                        text=True, timeout=3)
        peer = '127.0.0.1:' + str(int(row[2].split(':')[1], 16))
        if stats.count('127.0.0.1:8080') != 1 or peer not in stats.split():
            return None
        fields = {k:int(v) for k,v in re.findall(r'(\w+):(\d+)', stats)}
        if (fields['lastsnd'] < 90000 or fields['lastrcv'] < 90000 or fields['notsent'] != sent):
            return None
        return (pid, row[9], peer, sent, fields['bytes_sent'], fields['bytes_acked'], fields['bytes_received'])
    except (OSError, subprocess.SubprocessError, KeyError, ValueError, IndexError):
        return None


def drain_port(port, timeout, tcp=Path('/proc/net/tcp')):
    """Wait for a gap on the listener about to restart, including local clients."""
    if port not in (8080, 8091):
        raise ValueError('Unexpected board port')
    start = time.monotonic()
    next_log = 0
    prior, since, next_sample = None, 0, 0
    while True:
        rows = [line.split() for line in tcp.read_text().splitlines()[1:]]
        # Include CLOSE_WAIT. A disconnected caller can still have a
        # running request handler, which the HTTP server joins on exit.
        pending = [row for row in rows if row[3] in ('01','08') and int(row[1].split(':')[1], 16) == port]
        active = len(pending)
        elapsed = time.monotonic() - start
        if not active:
            print('[deploy] Drained', port, 'in', round(elapsed, 2), 'seconds', flush=True)
            return
        if elapsed >= timeout:
            raise SystemExit(f'Port {port} still serving active requests. Aborting handoff.')
        # Older releases had no write timeout. Only let normal supervised
        # shutdown handle a single outbound stall behind verified standby.
        # Never reset a socket or bypass draining other requests.
        if port == 8080 and active == 1 and elapsed >= next_sample:
            sample = blocked_writer(pending[0])
            next_sample = elapsed + 10
            if not sample or sample != prior:
                prior, since = sample, elapsed
            elif elapsed - since >= 120:
                print('[deploy] One stalled response unchanged for 120s under standby. '
                      'Continuing with supervised shutdown.', flush=True)
                return
        if elapsed >= next_log:
            print('[deploy] Waiting for', port, 'connections', active, 'elapsed', int(elapsed), flush=True)
            next_log += 30
        time.sleep(0.1)


def measure(host, endpoint, work):
    # Loopback avoids a dependency on public hairpin NAT. Caddy still
    # terminates TLS using the real hostname and the ordinary public routes.
    samples, failures, changes = 0, 0, []
    longest = 0
    day = datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat()
    path = endpoint + ("?date="+day if endpoint == "/api/ribbon-snapshot" else "")
    context = ssl.create_default_context()
    handoff = None
    while not (work/'done').exists():
        if handoff is None and (work/'switching').exists():
            handoff = (samples, failures)
            print('[probe]', endpoint, 'preflight requests', samples, 'failures', failures,
                  'max-seconds', round(longest,3), flush=True)
            longest = 0
        started = time.monotonic()
        client = http.client.HTTPSConnection(host, timeout=20, context=context)
        client._create_connection = lambda addr, timeout, *args: socket.create_connection(('127.0.0.1',443), timeout)
        try:
            client.request("GET", path, headers={"Connection":"close"})
            response = client.getresponse()
            data = json.loads(response.read(4*1024*1024))
            if response.status != 200 or data.get("ok") is not True or not data.get("version"):
                raise ValueError('Not ready')
            if endpoint == '/api/integrity/status' and data.get('installed') is not True:
                raise ValueError('Missing integrity worker')
            if path != endpoint and (data.get("date") != day or not isinstance(data.get("scoreRowsByLeague"),dict)):
                raise ValueError('No score ribbon')
            if not changes or changes[-1] != data['version']:
                changes.append(data['version'])
                print('[probe]', endpoint, 'serving', data['version'], flush=True)
            (work/{'/api/status':'main-ready','/api/media-audit/status':'audit-ready',
                   '/api/integrity/status':'integrity-ready','/api/ribbon-snapshot':'scores-ready'}[endpoint]).touch()
        except Exception as exc:
            failures += 1
            print('[probe]', endpoint, 'failed', type(exc).__name__,
                  'stage', 'switch' if handoff else 'preflight',
                  'reason', getattr(exc, 'reason', None), 'time', round(time.time(), 3), flush=True)
        finally:
            client.close()
        samples += 1
        longest = max(longest, time.monotonic() - started)
        for _ in range(40):
            time.sleep(0.25)
            if (work/'switching').exists() or (work/'done').exists():
                break
    if handoff is not None:
        print('[probe]', endpoint, 'switch requests', samples-handoff[0],
              'failures', failures-handoff[1], 'max-seconds', round(longest,3), flush=True)
    print('[probe]', endpoint, 'total requests', samples, 'failures', failures,
          'versions', changes, flush=True)
    return samples > 0 and not failures


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('configure','observe','drain'))
    parser.add_argument('target')
    parser.add_argument('work', type=Path, nargs='?')
    args = parser.parse_args()
    if args.action == 'drain':
        drain_port(int(args.target), 360 if args.target == '8080' else 60)
        return
    if not args.work:
        parser.error('Missing work directory')
    if args.action == 'configure':
        (args.work/'Caddyfile').write_text(prepare(Path(args.target).read_text()))
        return
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        tasks = [pool.submit(measure, args.target, endpoint, args.work)
                 for endpoint in ('/api/status','/api/media-audit/status','/api/ribbon-snapshot','/api/integrity/status')]
        if not all(task.result() for task in tasks):
            raise SystemExit(1)


if __name__ == '__main__':
    main()
