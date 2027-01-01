"""Exercise both ticker publishers without credentials, provider access or systemd."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
import test_a416_verified_ticker as fixtures
import check_service_health as health


def load_backend():
    # Load the real handler without starting unrelated audit or discovery threads.
    pkg = types.ModuleType("sbb")
    pkg.__path__ = []
    src = types.ModuleType("sbb.current_news_v522")
    spec = importlib.util.spec_from_file_location("sbb.current_news_v523", ROOT / "sbb/current_news_v523.py")
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {"sbb": pkg, src.__name__: src}):
        spec.loader.exec_module(module)
    return module


class Timer(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.Refresh()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.backend = load_backend()
        self.backend._VM_EDITION = self.fixture.json
        self.backend._STATE_DIR = self.fixture.dir
        self.backend._STATE_PATH = self.fixture.dir / "unused.json"

    def test_credential_free_tick_retry_and_last_good(self):
        fixture = self.fixture
        self.assertEqual(fixture.refresh("vm_timer"), 0)
        self.assertTrue(fixture.calls)
        self.assertFalse(any("openai.com" in url or "highlightly.net" in url for url in fixture.calls))
        first = self.backend._vm_edition()
        self.assertEqual(first["trigger"], "vm_timer")
        self.assertGreaterEqual(first["headlineCount"], 5)
        self.assertNotIn("test-only", json.dumps(first))
        fixture.calls.clear()
        self.assertEqual(fixture.refresh("vm_timer"), 0)
        self.assertEqual(fixture.calls, [])
        older = json.loads(fixture.json.read_bytes())
        older.update(checkedAt=fixture.stamp, generatedAt=fixture.stamp)
        fixture.json.write_text(json.dumps(older))
        fixture.feed_failed = True
        self.assertNotEqual(fixture.refresh("vm_timer"), 0)
        self.assertEqual(self.backend._vm_edition()["checkedAt"], fixture.stamp)
        fixture.feed_failed = False
        self.assertEqual(fixture.refresh("vm_timer"), 0)
        self.assertNotEqual(self.backend._vm_edition()["checkedAt"], fixture.stamp)

    def test_read_only_endpoint_rejects_links_and_invalid_editions(self):
        class Handler:
            path = "/api/ticker/edition?anything=ignored"
            def do_GET(self):
                raise AssertionError("unexpected fallback")
        server = types.SimpleNamespace(Handler=Handler, CLOUD_MODE=True,
            send_json=lambda request, body, status, headers: (body, status),
            _history_worker_beat=Mock())
        m = self.backend
        with patch.dict(sys.modules, {"__main__": server}), patch.object(m.threading, "Thread"), patch.object(m, "_load"):
            m._install_into_server()
        self.assertEqual(Handler().do_GET()[1], 503)
        self.fixture.json.symlink_to(self.fixture.log)
        self.fixture.log.write_text('{"private": true}')
        self.assertEqual(Handler().do_GET()[1], 503)
        self.fixture.json.unlink()
        self.assertEqual(self.fixture.refresh("vm_timer"), 0)
        body, status = Handler().do_GET()
        self.assertTrue(body["ok"])
        self.assertEqual(status, 200)
        self.assertNotIn("sourceFetches", body)
        with patch.object(m._STOP, "wait", side_effect=[False, False, True]), patch.object(m, "_refresh") as legacy:
            m._worker()
            legacy.assert_not_called()
        self.assertEqual(m._response()["source"], "VM_PUBLIC_TICKER")
        self.assertEqual(server._history_worker_beat.call_count, 4)
        body["checkedAt"] = "2099-01-01T01:00:00Z"
        self.fixture.json.write_text(json.dumps(body))
        self.assertEqual(Handler().do_GET()[1], 503)

    def test_monitor_survives_either_publisher_failing(self):
        now = int(time.time())
        def read(url):
            if url == health.TICKER:
                raise TimeoutError("GitHub unavailable")
            if url.endswith("/api/ticker/edition"):
                return self.backend._vm_edition()
            return dict(ok=True, version="test", monitor="healthy", checkedAt=now, auditReady=True,
                        backupHealthy=True, offsiteVerified=True)
        self.assertEqual(self.fixture.refresh("vm_timer"), 0)
        result = health.check("https://board.invalid", "test", now, read)
        self.assertTrue(result["ok"])
        self.assertEqual(result["tickerPublisher"], "vm")
        self.fixture.json.unlink()
        self.assertEqual(health.check("https://board.invalid", "test", now, read)["alerts"], ["TICKER_UNAVAILABLE"])

    def test_timer_contract(self):
        script = ROOT / "cloud/vm/INSTALL-TICKER.sh"
        subprocess.run(["bash", "-n", str(script)], check=True)
        text = script.read_text()
        for token in ("OnActiveSec=10s", "OnUnitActiveSec=5min", "TimeoutStartSec=150s", "CacheDirectory=sbb-ticker",
                      "User=sportsbigboard", "/usr/bin/env -i", "SBB_TICKER_TRIGGER=vm_timer", "ProtectSystem=strict"):
            self.assertIn(token, text)
        self.assertNotIn("EnvironmentFile=", text)

    def test_browser_picks_freshest_verified_publisher_and_keeps_last_good(self):
        subprocess.run(["node", "-e", r"""
const assert=require('node:assert/strict');
global.window=global;
global.SBB_API={remote:true};
global.addEventListener=()=>{};
global.setInterval=()=>0;
global.document={
  documentElement:{dataset:{},style:{setProperty(){}}},
  querySelector(){return null;},
  getElementById(id){return id==='sbbSportsTickerV528Style'?{}:null;},
  addEventListener(){}
};
const now=Date.now();Date.now=()=>now;
const stamp=minutes=>new Date(now-minutes*60000).toISOString();
const edition=(age,headline)=>({schemaVersion:11,generatedAt:stamp(55),checkedAt:stamp(age),leagues:[
  {league:'NBA',items:[{headline,occurredAt:stamp(80)}]}
]});
let repo=edition(18,'Repo'),vm=edition(5,'Server');
global.fetch=async(url)=>{
  const payload=url.startsWith('/api/ticker/edition?')?vm:repo;
  return {ok:!!payload,status:503,json:async()=>payload};
};
require('./architecture/key-info-current-v520.js');
(async()=>{
  const t=window.SBB_SPORTS_TICKER;
  await t.refresh(true);
  assert.equal(t.rows()[0].headline,'Server');
  assert.equal(t.snapshot().sourceUrl,'/api/ticker/edition');
  repo=edition(4,'Newer');
  await t.refresh(true);
  assert.equal(t.rows()[0].headline,'Newer');
  repo=null; vm=edition(5,'Older');
  await t.refresh(true);
  assert.equal(t.rows()[0].headline,'Newer');
  vm=edition(-5,'Invalid');
  await t.refresh(true);
  assert.equal(t.rows()[0].headline,'Newer');
  vm=edition(0,'Recovered');
  await t.refresh(true);
  assert.equal(t.rows()[0].headline,'Recovered');
})().catch(error=>{console.error(error);process.exitCode=1;});
"""], cwd=ROOT, check=True)


if __name__ == "__main__":
    unittest.main()
