"""Prepare Caddy connection retries and measure both public TLS routes during release."""
import argparse
import concurrent.futures
import http.client
import json
from pathlib import Path
import re
import socket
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


def measure(host, endpoint, work):
    # Loopback avoids a dependency on public hairpin NAT. Caddy still
    # terminates TLS using the real hostname and the ordinary public routes.
    samples, failures, changes = 0, 0, []
    longest = 0
    while not (work/'done').exists():
        started = time.monotonic()
        client = http.client.HTTPSConnection(host, timeout=20)
        client._create_connection = lambda addr, timeout, *args: socket.create_connection(('127.0.0.1',443), timeout)
        try:
            client.request("GET", endpoint, headers={"Connection":"close"})
            response = client.getresponse()
            data = json.loads(response.read(1024*1024))
            if response.status != 200 or data.get("ok") is not True or not data.get("version"):
                raise ValueError('Not ready')
            if not changes or changes[-1] != data['version']:
                changes.append(data['version'])
                print('[probe]', endpoint, 'serving', data['version'], flush=True)
            (work/('main-ready' if endpoint == '/api/status' else 'audit-ready')).touch()
        except Exception as exc:
            failures += 1
            print('[probe]', endpoint, 'failed', type(exc).__name__, flush=True)
        finally:
            client.close()
        samples += 1
        longest = max(longest, time.monotonic() - started)
        for _ in range(40):
            time.sleep(0.25)
            if (work/'switching').exists() or (work/'done').exists():
                break
    print('[probe]', endpoint, 'requests', samples, 'failures', failures,
          'max-seconds', round(longest,3), 'versions', changes, flush=True)
    return samples > 0 and not failures


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('configure','observe'))
    parser.add_argument('target')
    parser.add_argument('work', type=Path)
    args = parser.parse_args()
    if args.action == 'configure':
        (args.work/'Caddyfile').write_text(prepare(Path(args.target).read_text()))
        return
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        tasks = [pool.submit(measure, args.target, endpoint, args.work)
                 for endpoint in ('/api/status','/api/media-audit/status')]
        if not all(task.result() for task in tasks):
            raise SystemExit(1)


if __name__ == '__main__':
    main()
