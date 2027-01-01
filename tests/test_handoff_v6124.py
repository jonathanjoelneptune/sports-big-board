"""Release gates and a real loopback request queued across a process change."""
import http.client
import json
import os
from pathlib import Path
from contextlib import closing
import socket
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from cloud.vm.handoff_checks import drain_port, prepare
from tools import ensure_history_v4 as ensure


class Handoff(unittest.TestCase):
    def test_each_retained_port_drains_independently(self):
        def tcp(*ports):
            return 'sl local_address rem_address st\n' + ''.join(
                f'0: 0100007F:{port:04X} 0100007F:FFFF 01\n' for port in ports)
        closing=tcp(8080).replace(' 01\n',' 08\n')
        with patch.object(Path, 'read_text', side_effect=[tcp(8080,8091),closing,tcp(8091),tcp(8080)]) as read:
            drain_port(8080, 2)
            drain_port(8091, 2)
            self.assertEqual(read.call_count, 4)
        with patch.object(Path, 'read_text', return_value=tcp(8080)), self.assertRaises(SystemExit):
            drain_port(8080, 0)

    def test_only_our_two_routes_change(self):
        text = """example.org {
    handle_path /api/media-audit/* {
        reverse_proxy 127.0.0.1:8091
    }
    reverse_proxy 127.0.0.1:8080
    header -Server
}
"""
        config = prepare(text)
        self.assertEqual(config.count("lb_try_duration 20s"), 2)
        self.assertIn("header -Server", config)
        self.assertEqual(config, prepare(config))
        with self.assertRaises(ValueError):
            prepare(text.replace('8080','3000'))

    @unittest.skipUnless(hasattr(socket,'recv_fds'), 'Unix-only listener retention')
    def test_notify_registration(self):
        from sbb_http_handoff import _register
        try:
            supervisor = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        except PermissionError:
            self.skipTest("Local sandbox disallows Unix datagrams, checked in Linux CI")
        with tempfile.TemporaryDirectory() as td, supervisor, socket.socket() as listener:
            path = str(Path(td)/'manager')
            supervisor.bind(path)
            supervisor.settimeout(5)
            listener.bind(('127.0.0.1',0))
            listener.listen()
            _register(listener,path)
            payload, fds, _, _ = socket.recv_fds(supervisor,256,1)
            self.assertEqual(payload,b'FDSTORE=1\nFDNAME=sbb-http')
            with socket.socket(fileno=fds[0]) as stored:
                self.assertEqual(stored.getsockname(),listener.getsockname())

    def test_request_survives_process_replacement(self):
        program = """
import os,sys,socket
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from sbb_http_handoff import listener,serve
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(sys.argv[1].encode())
if len(sys.argv)>3:
    os.dup2(int(sys.argv[3]),3)
    os.environ.update(LISTEN_FDS='1', LISTEN_PID=str(os.getpid()), LISTEN_FDNAMES='sbb-http')
s=listener(ThreadingHTTPServer, ('127.0.0.1',int(sys.argv[2])), Handler)
serve(s)
"""
        def stop(p):
            if p.poll() is None:
                p.terminate()
                p.wait(timeout=4)

        with socket.socket() as supervisor:
            supervisor.bind(('127.0.0.1',0))
            supervisor.listen(64)
            port = supervisor.getsockname()[1]
            fds = (supervisor.fileno(),)
            def launch(version, fds):
                p = subprocess.Popen([sys.executable,'-B','-c',program,version,str(port),*map(str,fds)],
                    env=dict(SBB_KEEP_LISTENER='1'),cwd=ROOT,pass_fds=fds,
                    stdout=subprocess.DEVNULL)
                self.addCleanup(stop,p)
                return p
            old = launch('old',fds)
            with closing(http.client.HTTPConnection('127.0.0.1', port, timeout=5)) as conn:
                conn.request('GET','/')
                self.assertEqual(conn.getresponse().read(),b'old')
                stop(old)
                # New process doesn't exist yet. The actual TCP handshake
                # must succeed and preserve this one request for its successor.
                conn.request('GET','/')
                new = launch('new', fds)
                self.assertEqual(conn.getresponse().read(), b'new')
                stop(new)

    def test_online_check_snapshot_and_concurrent_write(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td)/'history.sqlite3'
            repo = ensure.HistoryRepository(db)
            repo.put_scores('2026-12-31','NHL',[])
            observed = []
            initial = ensure._row_count
            def during(conn,table,*args):
                if not observed:
                    self.assertTrue(conn.in_transaction)
                    self.assertEqual(1,conn.execute("PRAGMA query_only").fetchone()[0])
                    repo.set_catalog_meta("live_writer","finished")
                    observed.append(ensure._meta_value(conn,"live_writer","missing"))
                return initial(conn,table,*args)
            with patch.object(ensure,'_row_count',side_effect=during):
                result = ensure.inspect_catalog(db,online=True)
            self.assertTrue(result['sqliteOk'])
            self.assertEqual(observed,['missing'])
            self.assertEqual(repo.catalog_meta("live_writer"), "finished")
            proc = subprocess.run([sys.executable, str(ROOT/'tools/ensure_history_v4.py'),
                '--database',str(db),'--state-dir',td,'--online','--check-only'],capture_output=True,check=True)
            self.assertEqual(json.loads(proc.stdout)['action'],'ONLINE_READ_ONLY')
            self.assertFalse((db.parent/'backups').exists())
            with sqlite3.connect(db) as conn:
                conn.execute('DROP TABLE history_source_media')
            self.assertFalse(ensure.inspect_catalog(db,online=True)['structuralOk'])

    def test_online_gate_excludes_offline_and_missing_files(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td)/'absent'
            self.assertFalse(ensure.inspect_catalog(db,online=True)['exists'])
            self.assertFalse(db.exists())
            with sqlite3.connect(db) as conn:
                conn.execute('CREATE TABLE sample(id INTEGER)')
            with self.assertRaisesRegex(RuntimeError,'WAL'):
                ensure.inspect_catalog(db,online=True)

    def test_release_order(self):
        deploy=(ROOT/'cloud/gcp/DEPLOY-FROM-GITHUB.sh').read_text().split("<<'REMOTE'\n",1)[1].rsplit('\nREMOTE',1)[0]
        subprocess.run(['bash','-n'],input=deploy,text=True,check=True)
        self.assertNotIn('systemctl restart caddy',deploy)
        run = deploy.split('# Check an existing WAL snapshot',1)[1]
        self.assertNotIn('systemctl stop sports-big-board-media-audit',run)
        self.assertLess(run.index('--check-only --online'),run.index('touch "$WORK/switching"'))
        self.assertLess(run.index('touch "$WORK/switching"'),run.index('systemctl restart sports-big-board\n'))
        self.assertLess(run.index('systemctl restart sports-big-board\n'),run.index('systemctl restart sports-big-board-media-audit'))
        self.assertLess(run.index('drain 8080'),run.index('systemctl restart sports-big-board\n'))
        self.assertLess(run.index('systemctl restart sports-big-board\n'),run.index('drain 8091'))
        self.assertLess(run.index('drain 8091'),run.index('systemctl restart sports-big-board-media-audit'))
        self.assertNotIn('! -f "$PREVIOUS/sbb_http_handoff.py"',run)
        self.assertIn('systemctl reload caddy',run)
        self.assertIn('FileDescriptorStoreMax=1',run)
        self.assertIn('trap rollback ERR HUP TERM INT',run)
        self.assertIn('INSTALL-TICKER.sh',run)


if __name__ == '__main__':
    unittest.main()
