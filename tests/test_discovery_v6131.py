"""Run against a materialized checkout. --measure also works on a pre-change copy.

Network operations are stubbed out. The event processing, SQL, classifier and
query selection are the real implementations from the checkout under test.
"""
from contextlib import ExitStack, closing
from http.client import HTTPConnection
from http.server import HTTPServer
from threading import Thread
from pathlib import Path
from unittest.mock import patch
import json
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
state = tempfile.TemporaryDirectory()
with patch.dict(os.environ, {'SBB_STATE_DIR': state.name, 'HOME': state.name}):
    import server
from sbb.history_repository import HistoryRepository

DAY = '2026-03-25'


class ViewerPolicy(unittest.TestCase):
    def test_only_idle_intervals_accept_recent_finals(self):
        with (patch.object(server.sbb_load, 'pressure', return_value='media-playback') as reason,
              patch.object(server,'_history_work_mode',return_value='balanced') as mode,
              patch.object(server,'CLIENT_ACTIVITY_STATE',{'lastMedia':0,'lastInteractive':0}),
              patch.object(server,'HISTORY_DISCOVERY_STATE',{}),
              patch.object(server,'_media_foreground_busy',return_value=False) as busy):
            status=server._history_background_status()
            self.assertFalse(status['canWork'])
            self.assertTrue(status['recentOnly'])
            busy.return_value=True
            self.assertFalse(server._history_background_status()['recentOnly'])
            busy.return_value=False
            mode.return_value='playback'
            self.assertFalse(server._history_background_status()['recentOnly'])
            mode.return_value='search'
            for why in ('storage-pressure','resource-pressure'):
                reason.return_value=why
                status=server._history_background_status()
                self.assertFalse(status['canWork'])
                self.assertFalse(status['recentOnly'])


def game_day(i):
    return f'2026-03-{i+1:02}'


def event(i):
    return {'id': str(401000100+i), 'espnEventId': str(401000100+i), 'completed': True, 'league': 'NBA',
            'awayTeam': {'name': 'Brooklyn Nets'}, 'homeTeam': {'name': 'Los Angeles Lakers'}}


def recap(i):
    return {'id': 'green' + str(i), 'youtubeId': 'greengame' + str(i).zfill(2),
            'title': 'Brooklyn Nets vs Los Angeles Lakers Game Recap', 'durationSeconds': 210,
            'overview': True, 'verifiedPlayable': True}


class Discovery(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        folder = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.repo = HistoryRepository(folder/'test.sqlite3')
        for i in range(24):
            self.repo.put_scores(game_day(i), 'NBA', [event(i)])
        self.patch = lambda name, **kw: stack.enter_context(patch.object(server, name, **kw))
        self.patch('HISTORY_REPOSITORY', new=self.repo)
        self.patch('STATE_DIR', new=folder)
        if hasattr(server, 'HISTORY_STRATEGIES'):
            self.patch('HISTORY_STRATEGIES', new=server.discovery_policy.Strategies())
        self.patch('_media_foreground_busy', return_value=False)
        self.native = self.patch('_history_event_media_no_quota', return_value=[])
        self.patch('_official_youtube_history_upload_results', return_value=[])
        self.patch('_official_youtube_history_activity_results', return_value=[])
        self.page = self.patch('_youtube_html_video_renderers', return_value=[])
        self.index = self.patch('_search_engine_youtube_links', return_value=[])
        self.paid = self.patch('_official_youtube_history_day_search_results', return_value=[])
        self.patch('urlopen', side_effect=AssertionError('unexpected network call'))

    def discover(self, i, **kw):
        return server._history_discover_event(game_day(i), 'NBA', event(i), **kw)

    def measure(self):
        # One 24-game batch of archived events. Simulate an empty provider with
        # 10 ms per public lookup. No quota-funded search is authorized here.
        def empty(*args, **kw):
            time.sleep(.010)
            return []
        self.page.side_effect = self.index.side_effect = empty
        read = self.patch('_history_event_catalog_state', wraps=server._history_event_catalog_state)
        with patch.object(self.repo, '_read_connect', wraps=self.repo._read_connect) as sql:
            start = time.perf_counter()
            results = [self.discover(i, allow_search_rescue=False) for i in range(24)]
            elapsed = time.perf_counter()-start
        self.assertEqual(self.native.call_count, 24)
        self.paid.assert_not_called()
        self.assertFalse(any(r['errors'] for r in results))
        return dict(version=server.APP_VERSION, cases=len(results), publicCalls=self.page.call_count+self.index.call_count,
                    primaryCalls=self.native.call_count, catalogReads=read.call_count, readConnections=sql.call_count,
                    seconds=round(elapsed, 3), fallbackSeconds=round(sum(r['fallbackSeconds'] for r in results), 3))

    def test_deferred_web_does_not_claim_exhaustion_or_block_official_lookup(self):
        for idx in range(3):
            self.discover(idx, allow_search_rescue=False)
        self.assertEqual((self.page.call_count, self.index.call_count), (6,6))
        partial = self.discover(3, allow_search_rescue=False)
        self.assertFalse(partial['fallbackAttempted'])
        self.assertFalse(partial['catalogComplete'])
        self.assertEqual(partial['state'], 'PENDING_RETRY')
        self.paid.return_value = [recap(4)]
        result = self.discover(4)
        self.assertTrue(result['fallbackHit'])
        self.assertEqual(result['bestTier'], 'green')
        self.assertEqual((self.page.call_count, self.index.call_count), (6,6))
        stats = {r['provider']: r for r in server.HISTORY_STRATEGIES.snapshot()}
        self.assertEqual(stats['youtube-public-page']['skipped'], {'cooldown':2})
        self.assertEqual(stats['youtube-official-day-search']['upgrades'], 1)
        self.assertEqual(stats['official-native']['upgrades'], 0)
        self.assertEqual(stats['official-native']['attempts'], 5)

    def test_native_success_and_media_pressure(self):
        self.native.return_value = [recap(5)]
        result = self.discover(5)
        self.assertTrue(result['shortCircuited'])
        self.native.return_value = []
        with patch.object(server,'_media_foreground_busy',return_value=True):
            result = self.discover(6)
        self.assertFalse(result['fallbackAttempted'])
        self.assertFalse(result['catalogComplete'])
        self.page.assert_not_called()
        self.index.assert_not_called()
        self.paid.assert_not_called()

    def test_lease_blocks_manual_or_competing_discovery_without_exposing_owner(self):
        event_id=event(1)['id']
        key=self.repo.canonical_event_key('NBA',event_id)
        owner='media-repair:1:'+'a'*32
        self.assertTrue(self.repo.claim_event(key,owner))
        result=self.discover(1,force=True)
        self.assertEqual(result['state'],'IN_PROGRESS')
        self.native.assert_not_called()
        def accepts(peer='127.0.0.1',headers=None,token=owner):
            return server._history_repair_lease(peer,headers or {},{'repairLease':token},'NBA',event_id)
        self.assertFalse(accepts(peer='192.0.2.1'))
        self.assertFalse(accepts(headers={'X-Forwarded-For':'127.0.0.1'}))
        self.assertFalse(accepts(token=owner+'x'))
        self.assertTrue(accepts())
        self.assertNotIn(owner,str(server._history_public_claims(time.time())))
        self.discover(1,force=True,repair_mode=True,lease_held=True)
        self.native.assert_called_once()
        self.assertTrue(accepts())
        self.repo.release_event_claim(key,owner)
        self.assertFalse(accepts())

    def test_local_repair_http_does_not_imitate_viewer(self):
        event_id=event(1)['id']
        owner='media-repair:2:'+'b'*32
        self.assertTrue(self.repo.claim_event(self.repo.canonical_event_key('NBA',event_id),owner))
        activity={'lastInteractive':0}
        request={'eventId':event_id,'date':game_day(1),'league':'NBA','force':True,
                 'repairMode':True,'repairLease':owner}
        with (HTTPServer(('127.0.0.1',0),server.Handler) as api,
              patch.object(server,'CLIENT_ACTIVITY_STATE',activity),
              patch.object(server,'_touch_history_focus') as focus):
            api.timeout=3
            def post(data):
                thread=Thread(target=api.handle_request,daemon=True)
                thread.start()
                with closing(HTTPConnection(*api.server_address,timeout=5)) as conn:
                    conn.request('POST','/api/history/event/discover',json.dumps(data),
                                 {'Content-Type':'application/json','Connection':'close'})
                    response=conn.getresponse()
                    body=json.loads(response.read())
                thread.join(timeout=4)
                return response.status,body
            self.assertEqual(post(dict(request,repairLease='stale'))[0],409)
            self.assertEqual(post(dict(request,eventId=event(2)['id']))[0],409)
            self.native.assert_not_called()
            status,response=post(request)
            self.assertEqual(status,200,response)
            self.assertEqual(response['plan']['eventId'],event_id)
            self.assertNotIn(owner,str(response))
            self.native.assert_called_once()
            self.paid.assert_not_called()
            focus.assert_not_called()
            self.assertEqual(activity['lastInteractive'],0)
            status,response=post(dict(request,repairMode=False))
            self.assertEqual(status,200,response)
            self.assertEqual(response['result']['state'],'IN_PROGRESS')
            self.native.assert_called_once()
            focus.assert_called_once()
            self.assertGreater(activity['lastInteractive'],0)

    def test_claim_is_released_on_failure(self):
        with patch.object(server,'_history_claimed_event',side_effect=RuntimeError),self.assertRaises(RuntimeError):
            self.discover(0)
        self.assertEqual(self.repo.active_event_claims(),[])

    def test_repair_keeps_primary_and_owns_its_fallback(self):
        result = self.discover(1, force=True, repair_mode=True)
        self.native.assert_called_once()
        self.page.assert_not_called()
        self.index.assert_not_called()
        self.paid.assert_not_called()
        self.assertFalse(result['catalogComplete'])

    def test_public_success_resets_cooldown_and_prevents_duplicate_work(self):
        web = self.patch('_historical_youtube_web_results', return_value=[recap(8)])
        result = self.discover(8)
        self.assertEqual(result['bestTier'], 'green')
        self.assertTrue(result['fallbackHit'])
        web.assert_called_once()
        self.index.assert_not_called()
        self.paid.assert_not_called()


class Policy(unittest.TestCase):
    def test_rotation_and_recovery_probes(self):
        policy = server.discovery_policy
        words = list(range(7))
        self.assertEqual({q for n in range(4) for q in policy.variants(words, (n, 2))}, set(words))
        now = 0
        monitor = policy.Strategies(clock=lambda:now)
        key = ('youtube-public-page', 'NBA', 'green', 'empty')
        for _ in range(3):
            monitor.record(key, ok=True, items=0, improved=False, seconds=0.1)
        self.assertTrue(monitor.cooling(key))
        for i,other in enumerate(('youtube-public-index','NHL','gold','recent')):
            self.assertFalse(monitor.cooling(key[:i]+(other,)+key[i+1:]))
        now = 300
        self.assertFalse(monitor.cooling(key))
        monitor.record(key, ok=False, items=0, improved=False, seconds=0.1)
        self.assertEqual(monitor.snapshot()[-1]['cooldownSeconds'],600)
        monitor.record(key, ok=True, items=1, improved=True, seconds=0.1)
        self.assertFalse(monitor.cooling(key))

    def test_archive_exhaustion_does_not_consume_rescue_opportunity_or_disable_cache(self):
        with (tempfile.TemporaryDirectory() as td,
              patch.object(server.HISTORY_WORKER_LOCAL, 'name', 'green-gap-1', create=True),
              patch.object(server, 'read_youtube_key', return_value='dummy'),
              patch.object(server,'_official_youtube_day_search_cache_path',return_value=Path(td)/'cache.json') as cache,
              patch.object(server,'_history_reserve_green_search_rescue') as reserve,
              patch.object(server,'_history_youtube_budget_status',return_value={'remaining':40,'remainingByBucket':{'empty':0}}),
              patch.object(server.YOUTUBE_GATEWAY,'budget_status',return_value={'remaining':40}),
              patch.object(server,'_history_youtube_budget_take') as take):
            with self.assertRaisesRegex(server.discovery_policy.Deferred, 'quota'):
                server._official_youtube_day_search_catalog('NBA',DAY,budget_bucket='empty')
            cache.return_value.write_text(json.dumps(dict(savedAt=time.time(),data=[])))
            self.assertEqual(server._official_youtube_day_search_catalog('NBA',DAY,budget_bucket='empty'), [])
            reserve.assert_not_called()
            take.assert_not_called()


if __name__ == '__main__':
    if sys.argv[1:] == ['--measure']:
        case = Discovery()
        try:
            case.setUp()
            print('Isolated 24-game empty lookup fixture, 10 ms per query', json.dumps(case.measure()))
        finally:
            case.doCleanups()
    else:
        unittest.main()
