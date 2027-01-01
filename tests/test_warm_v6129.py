"""Exercise the transient serving process against isolated SQLite files."""
from datetime import datetime
import http.client
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from zoneinfo import ZoneInfo

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'cloud'/'vm'))
import warm_switch as switch


class Switching(unittest.TestCase):
    def test_temporary_routes(self):
        config="""example.org {
    encode zstd gzip
    handle_path /api/media-audit/* {
        reverse_proxy 127.0.0.1:8091
    }
    reverse_proxy 127.0.0.1:8080
    header -Server
}
"""
        updated=switch.configure(config)
        self.assertEqual(updated.count('method GET'),2)
        self.assertNotIn('POST',updated)
        self.assertIn('header -Server',updated)
        for port in (8080,8091):
            self.assertIn(f'127.0.0.1:{10000+port} 127.0.0.1:{port}',updated)
        self.assertEqual(updated, switch.configure(switch.prepare(config)))
        with self.assertRaises(ValueError):
            switch.configure(config.replace('8080','1234'))

    def test_no_early_acceptance(self):
        for body,kind in (({},'api'),({'ok':True,'version':'old'},'api'),
                          ({'ok':True,'date':'today','pending':True},'ribbon'),
                          ({'ok':True,'version':'new','canonical':True,'browserOwned':True},'audit')):
            with self.assertRaises(ValueError):
                switch.validate(body,kind,'new','today')
        deploy=(ROOT/'cloud/gcp/DEPLOY-FROM-GITHUB.sh').read_text()
        order=['"$SWITCH" warm ', 'ROUTING_WARM=1', '"$SWITCH" tls-warm ', 'drain 8080',
               'systemctl restart sports-big-board\n','drain 8091','"$SWITCH" primary ',
               '\nrestore_primary\n','"$SWITCH" tls-primary ','trap - ERR HUP INT TERM']
        positions=[deploy.index(name) for name in order]
        self.assertEqual(positions, sorted(positions))
        self.assertIn('trap cleanup EXIT',deploy)
        self.assertIn('if restore_primary || rm -f /run/sbb-standby-ready',deploy)
        self.assertIn('switch_link "$PREVIOUS"',deploy)

    def test_isolated_standby(self):
        day=datetime.now(ZoneInfo('America/Los_Angeles')).date().isoformat()
        version=(ROOT/'VERSION').read_text().strip()
        payload={'date':day,'version':version,'ok':True,'scoreRowsByLeague':{'NBA':[{'id':'42'}]},
                 'eventPlans':{},'generatedAt':time.time(),'ribbonRevision':'fixture','scoreGameCount':1}
        with tempfile.TemporaryDirectory() as directory:
            with sqlite3.connect(str(Path(directory)/'ribbon-snapshot.sqlite3')) as con:
                con.execute('CREATE TABLE ribbon_snapshot(day TEXT PRIMARY KEY, revision TEXT, generated_at REAL,payload_json TEXT,updated_at REAL)')
                con.execute('INSERT INTO ribbon_snapshot VALUES(?,?,?,?,?)',(day,'fixture',time.time(),json.dumps(payload),time.time()))
            con.close()
            with sqlite3.connect(str(Path(directory)/'day-state.sqlite3')) as con:
                con.execute('CREATE TABLE day_state(day TEXT PRIMARY KEY,snapshot_json TEXT)')
                con.execute('INSERT INTO day_state VALUES(?,?)',(day,json.dumps(payload)))
            con.close()
            proc=subprocess.Popen([sys.executable,'-B','sbb_release_standby.py'],cwd=ROOT,
                env=dict(PATH=os.environ['PATH'],HOME=directory,SBB_STATE_DIR=directory,
                         SBB_RELEASE_STANDBY='1',SBB_CLOUD_MODE='1',SBB_CANONICAL_SHADOW_ENABLED='0'),
                stdout=subprocess.DEVNULL)
            try:
                for _ in range(100):
                    self.assertIsNone(proc.poll())
                    try:
                        switch.probe('audit','warm','localhost',version,day)
                        break
                    except (ValueError, OSError):
                        time.sleep(.1)
                api=switch.probe('api','warm','localhost',version,day)
                self.assertFalse(any(t['alive'] for t in api['historyWorkerThreads']))
                audit=switch.probe('audit','warm','localhost',version,day)
                self.assertEqual(audit['workers'],[])
                self.assertEqual(audit['startupRecovery']['state'],'STANDBY')
                scores=switch.probe('ribbon','warm','localhost',version,day)
                self.assertEqual(scores['scoreRowsByLeague'],payload['scoreRowsByLeague'])
                for method,port,path,status in [('POST',18091,'/start',405),('POST',18080,'/api/work-mode',405),
                        ('GET',18080,'/server.py',404),('GET',18080,'/api/history/ribbon?date='+day,200)]:
                    c=http.client.HTTPConnection('127.0.0.1',port,timeout=3)
                    try:
                        c.request(method,path)
                        self.assertEqual(c.getresponse().status,status)
                    finally:
                        c.close()
            finally:
                proc.terminate()
                proc.wait(timeout=8)
            self.assertEqual(proc.returncode,0)


if __name__=='__main__':
    unittest.main()
