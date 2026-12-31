"""Run the real API on loopback. Simulate systemd and time, never touch VM units."""
import http.client
import importlib.util
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


guard = module('guard', 'cloud/vm/health_guard.py')
ready = module('ready', 'sbb/service_readiness.py')
LOCAL_ONLY = """
import os,runpy,socket,sys
root = sys.argv[1]
sys.path.insert(0,root)
os.chdir(root)
original = socket.getaddrinfo
def local(host,*args,**kw):
    if host not in ('127.0.0.1','::1','localhost',None):
        raise socket.gaierror('isolated recovery drill')
    return original(host,*args,**kw)
socket.getaddrinfo=local
runpy.run_path(os.path.join(root,'server.py'),run_name='__main__')
"""


class Recovery(unittest.TestCase):
    def test_backup_window(self):
        now = 1800000000
        with tempfile.TemporaryDirectory() as td, patch.object(guard, 'STATE', Path(td)):
            health = dict(status='running', checkedAt=now-68*60, remoteConfigured=True,
                          remoteVerified=False, lastRemoteSuccessAt=now-86400,
                          lastSuccessAt=now-86400, ok=False)

            def probe(**changes):
                (Path(td)/'backup-health.json').write_text(json.dumps(dict(health, **changes)))
                doc = dict(backup=guard.backup_health(now), checkedAt=now, status='healthy',
                           services={'main': {'ok': True}, 'audit': {'ok': True}})
                (Path(td)/'health-guard.json').write_text(json.dumps(doc))
                return ready.readiness(td, now=now, fallback=Path(td))[0]['offsiteVerified']

            self.assertTrue(probe())
            self.assertFalse(probe(status='failed'))
            self.assertFalse(probe(checkedAt=now-91*60))
            self.assertFalse(probe(lastRemoteSuccessAt=0))
            self.assertFalse(probe(lastRemoteSuccessAt=now-37*3600))
            self.assertFalse(probe(remoteConfigured=False))

    def test_actual_api_recovers_once(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        state = root/'state'
        state.mkdir()
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            port = s.getsockname()[1]
        env = dict(PATH=os.environ.get('PATH', ''), HOME=tmp.name, SBB_STATE_DIR=str(state),
                   SBB_BIND_HOST='127.0.0.1', PORT=str(port), SBB_CANONICAL_SHADOW_ENABLED='0',
                   SBB_MEDIA_AUDIT_ROLLING_ENABLED='0')
        processes = []
        log = (root/'isolated.log').open('w+')
        self.addCleanup(log.close)
        real_connection = http.client.HTTPConnection

        def launch():
            p = subprocess.Popen([sys.executable, '-I', '-B', '-u', '-c', LOCAL_ONLY, str(ROOT)],
                                 env=env, cwd=tmp.name, stdout=log, stderr=subprocess.STDOUT)
            processes.append(p)
            self.addCleanup(stop, p)
            for _ in range(150):
                if p.poll() is not None:
                    break
                c = real_connection('127.0.0.1', port, timeout=1)
                try:
                    c.request('GET', '/api/status')
                    row = json.loads(c.getresponse().read())
                    self.assertEqual(row['version'], (ROOT/'VERSION').read_text().strip())
                    self.assertTrue(row['ok'])
                    return
                except (OSError, http.client.HTTPException):
                    time.sleep(0.1)
                finally:
                    c.close()
            self.fail('Isolated board failed to start: ' + (root/'isolated.log').read_text()[-600:])

        def stop(p):
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait(timeout=5)

        def unit(*args):
            if args[0] == 'show':
                if processes[-1].poll() is not None:
                    return 'ActiveState=failed\nMainPID=0\nUnitFileState=enabled'
                return f'ActiveState=active\nMainPID={processes[-1].pid}\nUnitFileState=enabled'
            self.assertEqual(args, ('--no-block', 'start', guard.UNITS['main']))
            launch()
            return ''

        def connect(host, target, timeout):
            self.assertEqual((host, target), ('127.0.0.1', 8080))
            return real_connection(host, port, timeout=timeout)

        launch()
        marker = state/'saved-before-outage'
        marker.write_text('retain')
        service = guard.service
        disk = dict(mounted=True, pressure=False, totalBytes=50*guard.GIB, freeBytes=30*guard.GIB,
                    reserveBytes=10*guard.GIB, readOnly=False)
        with patch.multiple(guard, STATE=state, HISTORY=root/'history.json', CACHE=root/'no-cache',
                            DEPLOYING=root/'no-deploy', systemctl=unit, disk=lambda *args: dict(disk),
                            resources=lambda prev: (dict(cpuPercent=20, memoryTotalBytes=100,
                                                         memoryAvailableBytes=50), [0, 0]),
                            service=lambda name: service(name) if name=='main' else
                            dict(activeState='active', enabled=True, ok=True)), \
                patch.object(guard, 'HTTPConnection', connect), \
                patch.object(guard.time, 'time', side_effect=[1800000000+i*60 for i in range(5)]):
            self.assertTrue(guard.check()['services']['main']['ok'])
            stop(processes[0])
            self.assertFalse(guard.check()['actions'])
            self.assertFalse(guard.check()['actions'])
            action = guard.check()['actions']
            self.assertEqual(action, [dict(service='main', action='start', accepted=True)])
            self.assertTrue(guard.check()['services']['main']['ok'])
            self.assertEqual(len(processes), 2)
            self.assertEqual(marker.read_text(), 'retain')


if __name__ == '__main__':
    unittest.main()
