"""Exercise the actual ticker runner, including a synthetic ESPN feed and provider outages."""
from contextlib import redirect_stdout, redirect_stderr
from datetime import timedelta
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import refresh_sports_ticker_a416 as ticker
import refresh_sports_ticker_current as runner
import check_service_health

NEWS = (
    "San Diego Padres sign catcher to three-year deal",
    "Arizona Cardinals trade quarterback for two draft picks",
    "Brooklyn Nets guard returns from right ankle surgery",
    "Boston Bruins win overtime thriller against Detroit Red Wings",
    "Ohio State Buckeyes name new football head coach",
    "Tottenham striker out six weeks with hamstring injury",
    "Austin FC secures postseason berth after dramatic late goal",
)


class Response(io.BytesIO):
    status = 200
    headers = {'content-type': 'application/json'}


class Refresh(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.dir = Path(td.name)
        self.stamp = ticker.core.iso_z(ticker.core.utc_now() - timedelta(hours=2))
        self.sources = [source['url'] for source in ticker.core.ESPN_SOURCES]
        self.calls = []
        self.feed_failed = False
        self.json = self.dir / ticker.TICKER
        self.log = self.dir / ticker.LOG

    def fetch(self, req, **kw):
        url = req.full_url
        self.calls.append(url)
        url = url.partition('?')[0]
        if req.has_header('X-rapidapi-key') or url == ticker.core.OPENAI_API_URL:
            raise HTTPError(url, 429, "limited", {}, io.BytesIO(b'{"error":{"code":"insufficient_quota"}}'))
        if self.feed_failed:
            raise TimeoutError('Source unavailable')
        if url in self.sources and self.sources.index(url) < len(NEWS):
            i = self.sources.index(url)
            article = {'id': i, 'published': self.stamp, 'headline': NEWS[i],
                       'description': NEWS[i], 'links': {'web': {'href': f'https://example.org/story/{i}'}}}
            return Response(json.dumps({'articles': [article]}).encode())
        return Response(b'{"articles": [], "events": []}')

    def refresh(self, trigger='push'):
        env = {'OPENAI_API_KEY': 'test-only', 'HIGHLIGHTLY_API_KEY': 'test-only',
               'SBB_TICKER_TRIGGER': trigger}
        with patch.dict(os.environ, env), patch.object(sys, 'argv', ['ticker', '--data-dir', str(self.dir)]), \
                patch('urllib.request.urlopen', self.fetch):
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                return runner.main()

    def test_public_refresh_unchanged_and_failure(self):
        self.assertEqual(self.refresh(), 0)
        first = json.loads(self.json.read_bytes())
        self.assertFalse(any('highlightly.net' in url or 'openai.com' in url for url in self.calls))
        self.assertGreaterEqual(first['headlineCount'], 5)
        self.assertEqual(first['editorFallback']['reason'], 'source_only')
        self.assertIn(NEWS[0], (self.dir / 'sports-ticker.txt').read_text())
        self.assertLess(self.log.stat().st_size, 16384)
        self.assertNotIn('test-only', self.log.read_text())
        self.assertNotIn('rawResponse', self.log.read_text())
        self.calls.clear()
        self.assertEqual(self.refresh('workflow_dispatch'), 0)
        self.assertEqual(self.calls, [])
        first.update(generatedAt=self.stamp, checkedAt=self.stamp)
        self.json.write_text(json.dumps(first))
        self.assertEqual(self.refresh('schedule'), 0)
        checked = json.loads(self.json.read_bytes())
        self.assertEqual(checked['generatedAt'], self.stamp)
        self.assertNotEqual(checked['checkedAt'], self.stamp)
        self.assertEqual(checked['sourceCandidateHash'], first['sourceCandidateHash'])
        before = self.json.read_bytes()
        self.feed_failed = True
        self.assertNotEqual(self.refresh('local'), 0)
        self.assertEqual(before, self.json.read_bytes())
        self.assertEqual(json.loads(self.log.read_bytes())['status'], 'failed')

    def test_dispatch_limits_and_persistent_backoff(self):
        self.assertEqual(self.refresh('workflow_dispatch'), 0)
        self.assertEqual(sum('highlightly.net' in url for url in self.calls), 1)
        self.assertEqual(self.calls.count(ticker.core.OPENAI_API_URL), 1)
        report = json.loads(self.log.read_bytes())
        self.assertEqual(set(report['retryAfter']), {'editor', 'highlightly'})
        self.assertEqual(report['editorHttpStatus'], 429)
        self.assertEqual(report['status'], 'ok')
        self.calls.clear()
        self.assertEqual(self.refresh('local'), 0)
        self.assertFalse(any('highlightly.net' in url or 'openai.com' in url for url in self.calls))

    def test_only_last_verified_sources_suppress_duplicate_runs(self):
        now = ticker.core.utc_now()
        data = dict(leagues=[{'items': [{}]}], trigger='workflow_dispatch')
        data['checkedAt'] = ticker.core.iso_z(now-timedelta(minutes=21))
        self.assertTrue(ticker.recent(data, now, 'schedule'))
        self.assertFalse(ticker.recent(data, now, 'workflow_dispatch'))
        data['checkedAt'] = ticker.core.iso_z(now-timedelta(minutes=31))
        self.assertFalse(ticker.recent(data, now, 'schedule'))
        data['checkedAt'] = ticker.core.iso_z(now+timedelta(minutes=1))
        self.assertFalse(ticker.recent(data, now, 'schedule'))

    def test_unchanged_but_verified_edition(self):
        age = ticker.core.utc_now()
        data = {'generatedAt': self.stamp, 'checkedAt': ticker.core.iso_z(age)}
        report = check_service_health.check('', '', int(age.timestamp()), read=lambda url: data)
        self.assertEqual(report['tickerAgeSeconds'], 0)
        self.assertNotIn('TICKER_STALE', report['alerts'])


    def test_browser_fallback_and_expiration(self):
        subprocess.run(['node', '-e', r"""
const assert=require('node:assert/strict');
const label={}, styles={setProperty(){}};
let now=Date.now();
Date.now=()=>now;
global.window=global;
global.addEventListener=()=>{};
global.setInterval=()=>0;
global.document={
  documentElement:{dataset:{},style:styles},
  querySelector(){return null;},
  getElementById(id){if(id==='keyInfoState')return label;if(id==='sbbSportsTickerV528Style')return {};return null;},
  addEventListener(){}
};
const asOf=hours=>new Date(now-hours*3600000).toISOString();
const edition=(h,name)=>({schemaVersion:11,generatedAt:asOf(h),leagues:[
  {league:'NFL',items:[{headline:name,occurredAt:asOf(h)}, {headline:'Expired',occurredAt:asOf(27)}]}
]});
const requests=[];
let replies=[edition(30,'Stale'),edition(0,'New')];
global.fetch=async(url,opts)=>{
  requests.push(url);
  if(url.startsWith('https://api.github.com/'))assert.equal(opts.headers.Accept,'application/vnd.github.raw+json');
  const reply=replies.shift();
  return {ok:!!reply,status:503,json:async()=>reply};
};
require('./architecture/key-info-current-v520.js');
(async()=>{
  const ticker=window.SBB_SPORTS_TICKER;
  await ticker.refresh(true);
  assert.equal(requests.length,2);
  assert.deepEqual(ticker.rows().map(r=>r.headline),['New']);
  replies=[null,null,edition(2,'Old snapshot')];
  await ticker.refresh(true);
  assert.equal(ticker.rows()[0].headline,'New');
  now+=7200000;
  await ticker.refresh(true);
  assert.equal(label.textContent,'Feed delayed');
  now+=86400000;
  await ticker.refresh(true);
  assert.equal(ticker.rows().length,0);
  assert.equal(label.textContent,'Awaiting news');
  replies=[null,null,edition(0,'Bundled')];
  await ticker.refresh(true);
  assert.equal(ticker.rows()[0].headline,'Bundled');
  assert.equal(ticker.snapshot().stale,false);
})().catch(error=>{console.error(error);process.exitCode=1;});
"""], cwd=ROOT, check=True)


if __name__ == '__main__':
    unittest.main()
