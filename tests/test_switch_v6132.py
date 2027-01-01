"""Verify the persistent proxy, failure paths, and the integrity handoff."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT/'cloud'/'vm')]
import warm_switch as switch
import sbb_release_standby as standby

CONFIG = """localhost:18443 {
    bind 127.0.0.1
    tls internal
    handle_path /api/media-audit/* {
        reverse_proxy 127.0.0.1:8091
    }
    reverse_proxy 127.0.0.1:8080
    header -Server
}
"""


class SwitchTests(unittest.TestCase):
    def test_repeat_install(self):
        first = switch.configure(CONFIG)
        self.assertEqual(first, switch.configure(first))
        self.assertEqual(first.count("try_files /sbb-standby-ready"), 2)
        self.assertIn('/api/integrity/status', first)
        with self.assertRaises(ValueError):
            switch.configure(first.replace(switch.END, '', 1))
        script = (ROOT/'cloud/gcp/DEPLOY-FROM-GITHUB.sh').read_text()
        handoff = script.split('touch "$WORK/switching"', 1)[1].split('finish_probes', 1)[0]
        self.assertNotIn('reload', handoff)
        self.assertIn('touch /run/sbb-standby-ready', handoff)
        self.assertIn('rm -f /run/sbb-standby-ready', script.split('restore_primary(){')[1].split('}')[0])
        self.assertIn('SBB_CAPTURE_INTEGRITY=1', script)

    def test_snapshot_keeps_original_heartbeat(self):
        with patch.object(standby, 'HTTPConnection') as factory:
            conn = factory.return_value
            resp = conn.getresponse.return_value
            resp.status = 200
            source = dict(version='fixture', ok=True, installed=True, resultHeartbeat=5)
            resp.read.return_value = json.dumps(source).encode()
            report = standby.capture_integrity()
            self.assertEqual(report['resultHeartbeat'], 5)
            self.assertGreater(report['standbySnapshotAt'], 5)
            conn.close.assert_called_once()
            switch.validate(report, 'integrity', 'release', 'today')
            for bad in (dict(report), dict(source, installed=False), dict(source, ok=False)):
                resp.read.return_value = json.dumps(bad).encode()
                with self.assertRaises(RuntimeError):
                    standby.capture_integrity()
            with self.assertRaises(ValueError):
                switch.validate(dict(source, installed=False), 'integrity', 'release', 'today')

    def test_integrity_transport_retries_are_bounded_and_require_real_health(self):
        with patch.object(standby, 'HTTPConnection') as factory, patch.object(standby.time, 'sleep') as delay:
            conn = factory.return_value
            resp = conn.getresponse.return_value
            resp.status = 200
            resp.read.return_value = json.dumps(dict(ok=True, installed=True, resultHeartbeat=8)).encode()
            conn.getresponse.side_effect = [TimeoutError(), http.client.RemoteDisconnected(), resp]
            self.assertEqual(standby.capture_integrity()['resultHeartbeat'], 8)
            self.assertEqual((factory.call_count,conn.close.call_count,delay.call_count), (3,3,2))
            factory.reset_mock()
            delay.reset_mock()
            conn.getresponse.side_effect = TimeoutError
            with self.assertRaises(TimeoutError):
                standby.capture_integrity()
            self.assertEqual((factory.call_count,conn.close.call_count,delay.call_count), (4,4,3))
            factory.reset_mock()
            conn.getresponse.side_effect = [resp]
            resp.status = 503
            with self.assertRaises(RuntimeError):
                standby.capture_integrity()
            self.assertEqual(factory.call_count, 1)

    @unittest.skipUnless(shutil.which('caddy') and shutil.which('openssl'), 'Requires local Caddy and OpenSSL')
    def test_real_https_switch(self):
        class Backend(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(self.server.role.encode())
            do_POST = do_GET

        with ExitStack() as stack:
            folder = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            config = switch.configure(CONFIG).replace('root /run', f'root {folder}')
            with socket.socket() as unused:
                unused.bind(('127.0.0.1',0))
                port = unused.getsockname()[1]
            for n in (8080,8091,18080,18091):
                srv = stack.enter_context(ThreadingHTTPServer(('127.0.0.1',0), Backend))
                srv.role = str(n)
                threading.Thread(target=srv.serve_forever,daemon=True,args=(.03,)).start()
                stack.callback(srv.shutdown)
                config = config.replace(f'127.0.0.1:{n}', f'127.0.0.1:{srv.server_port}')
            subprocess.run(['openssl','req','-x509','-noenc','-newkey','rsa:2048',
                            '-days','1','-subj','/CN=localhost','-addext','subjectAltName=DNS:localhost',
                            '-keyout','local.key','-out','local.crt'], cwd=folder, check=True, capture_output=True)
            config = config.replace('tls internal','tls local.crt local.key').replace('localhost:18443', f'localhost:{port}')
            (folder/'Caddyfile').write_text('{\n admin off\n auto_https disable_redirects\n}\n'+config)
            proc = subprocess.Popen(['caddy','run','--config','Caddyfile','--adapter','caddyfile'], cwd=folder,
                                    env=dict(os.environ, HOME=str(folder), XDG_DATA_HOME=str(folder)),
                                    stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            stack.callback(proc.wait, 6)
            stack.callback(proc.terminate)
            marker = folder/'sbb-standby-ready'
            context = ssl.create_default_context(cafile=str(folder/'local.crt'))
            def request(path, method='GET'):
                client = http.client.HTTPSConnection('localhost', port, context=context,timeout=5)
                try:
                    client.request(method,path,headers={'Connection':'close'})
                    response = client.getresponse()
                    self.assertEqual(response.status, 200)
                    return int(response.read())
                finally:
                    client.close()
            for _ in range(100):
                self.assertIsNone(proc.poll())
                try:
                    if request('/api/status') == 8080:
                        break
                except ConnectionRefusedError:
                    time.sleep(.03)
            paths = ['/api/status','/api/media-audit/status','/api/integrity/status','/api/ribbon-snapshot?date=2026-12-31']
            def roundtrip(i):
                key = i%len(paths)
                role = request(paths[key])
                self.assertIn(role, [8091,18091] if key==1 else [8080,18080])
                return role
            with ThreadPoolExecutor(6) as pool:
                futures = [pool.submit(roundtrip,i) for i in range(400)]
                for _ in range(10):
                    marker.touch()
                    self.assertEqual([request(p) for p in paths],[18080,18091,18080,18080])
                    self.assertEqual(request('/api/status','POST'),8080)
                    self.assertEqual(request('/api/media-audit/status','POST'),8091)
                    self.assertEqual(request('/api/history/worker-console'),8080)
                    marker.unlink()
                    self.assertEqual([request(p) for p in paths],[8080,8091,8080,8080])
                for f in futures:
                    f.result()
            self.assertIsNone(proc.poll())


if __name__=='__main__':
    unittest.main()
