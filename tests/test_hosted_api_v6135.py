"""Exercise production HTTP handling with a temporary database and no provider."""
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.request import urlopen
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class RoundupIntegration(unittest.TestCase):
    def test_snapshot_only(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, SBB_STATE_DIR=tmp, SBB_RELEASE_STANDBY='1'):
            import server
            from sbb.hosted_roundups import HostedRoundups
            from sbb.history_repository import HistoryRepository
            state = Path(tmp)
            repo = HistoryRepository(state/'sample.sqlite3')
            def score(event, away, home, **extra):
                return dict(id=event, espnEventId=event, completed=True,
                            awayTeam={'name':away}, homeTeam={'name':home}, **extra)
            repo.put_scores('2026-12-31', 'NBA', [
                score('1234','Miami Heat','Oklahoma City Thunder'),
                score('1235','Denver Nuggets','Minnesota Timberwolves',state={'completed':False}),
                score('1236','Los Angeles Lakers','New Orleans Pelicans',status='Postponed')])
            repo.put_scores('2026-12-27', 'NFL', [
                score('5678','New England Patriots','New York Jets')])
            with patch.object(server, 'HISTORY_REPOSITORY', repo):
                service = HostedRoundups(state, ROOT/'data'/'hosted-roundups.json',
                    load_events=server._hosted_events, fetch=lambda *_: self.fail('unexpected API call'),
                    can_poll=lambda:False, reviews_path=state/'hosted-reviews.json')
                service.refresh()
                self.assertEqual(len(service.payload('', 'week')['episodes']),3)
                self.assertEqual(len(service.payload('', 'day')['episodes']),3)
                with patch.object(server, '_HOSTED_ROUNDUPS', service), \
                     patch.object(repo, 'catalog_events', side_effect=AssertionError('viewer hit database')), \
                     ThreadingHTTPServer(('127.0.0.1',0),server.Handler) as http:
                    loop = threading.Thread(target=http.serve_forever, kwargs={'poll_interval':0.03}, daemon=True)
                    loop.start()
                    def read(query):
                        with urlopen('http://127.0.0.1:%d/api/hosted-roundups?'%http.server_port + query, timeout=3) as r:
                            self.assertIn('no-store',r.headers['Cache-Control'])
                            return json.load(r)
                    try:
                        a = read('date=2026-12-31&period=day&league=NBA')
                        self.assertTrue(a['ready'])
                        self.assertEqual(a['status']['callsToday'],0)
                        [ep] = a['episodes']
                        [segment] = ep['chapters']
                        self.assertEqual((segment['canonicalEventKey'],segment['startSeconds'],segment['endSeconds']),
                                         ('NBA:1234',0,153))
                        self.assertFalse(segment['verifiedPlayable'])
                        self.assertNotIn('recapTier',segment)
                        self.assertEqual(read('date=2026-12-31&period=game')['episodes'],[ep])
                        [nfl] = read('date=2026-12-27&period=week&league=NFL')['episodes']
                        self.assertEqual(nfl['chapters'][0]['canonicalEventKey'],'NFL:5678')
                        self.assertFalse(nfl['verifiedPlayable'])
                        for invalid in ('period=game','date=2026-02-30','period=any','league=bad'):
                            with self.assertRaises(HTTPError) as failure:
                                read(invalid)
                            self.assertEqual(failure.exception.code,400)
                    finally:
                        http.shutdown()
                        loop.join(2)


if __name__ == '__main__':
    unittest.main()
