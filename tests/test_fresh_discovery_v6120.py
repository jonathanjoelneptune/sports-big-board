"""Real SQLite and fake provider responses. No API keys, network, or production writes."""
import concurrent.futures
from datetime import date, timedelta
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
state = tempfile.TemporaryDirectory()
with patch.dict(os.environ, {'SBB_STATE_DIR': state.name, 'HOME': state.name}):
    import server
from sbb import fresh_discovery as fresh
from sbb.history_repository import HistoryRepository
from sbb.provider_limits import HighlightlyGate, SearchBudget
from sbb.youtube_gateway import YouTubeGateway, YouTubeRateLimited

DAY = '2026-12-31'
YESTERDAY = (date.fromisoformat(DAY) - timedelta(days=1)).isoformat()
ROW = {'id': '401910226', 'espnEventId': '401910226', 'source': 'ESPN', 'date': DAY+'T18:00Z',
       'awayTeam': {'name': 'San Antonio Spurs', 'abbreviation': 'SA'},
       'homeTeam': {'name': 'Charlotte Hornets', 'abbreviation': 'CHA'},
       'league': 'NBA', 'state': {'description':'Final', 'status':'post'}, 'completed': True}


class DayStateStatus(unittest.TestCase):
    def test_provider_states_and_full_time_abbreviation(self):
        from sbb.day_state import _event_status
        for row, expected in [
            ({"status": "Halftime"}, "LIVE"),
            ({"status": "End of 1st", "state": {"status": "in", "completed": False}}, "LIVE"),
            ({"status": {"type": {"state": "in", "description": "End of 3rd"}}}, "LIVE"),
            ({"status": "Final", "state": {"status": "in"}}, "LIVE"),
            ({"status": "12/31 - 8:15 PM EST", "state": {"status": "pre"}}, "SCHEDULED"),
            ({"status": "FT"}, "FINAL"),
            ({"status": "Final/OT"}, "FINAL"),
            ({"status": {"type": "STATUS_FINAL"}}, "FINAL"),
            ({"status": "Postponed", "completed": True}, "POSTPONED"),
            ({"status": "Cancelled", "state": {"status": "post"}}, "CANCELLED"),
            ({"state": {"status": "post", "completed": True}}, "FINAL"),
        ]:
            with self.subTest(row=row):
                self.assertEqual(_event_status(row), expected)
                if expected != "FINAL":
                    self.assertFalse(fresh.final(row))


class Finals(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = HistoryRepository(Path(temp.name) / 'history.sqlite3')
        repo_patch = patch.object(server, 'HISTORY_REPOSITORY', self.repo)
        repo_patch.start()
        self.addCleanup(repo_patch.stop)

    def due(self, now=None):
        return list(fresh.candidates(self.repo, DAY, now or time.time(), ['NBA']))

    def test_final_signal_required(self):
        for status in ('postponed', 'cancelled', 'pre', 'in', 'suspended', 'incomplete', 'live'):
            self.assertFalse(fresh.final({'state': {'status': status}}))
        self.assertFalse(fresh.final({'completed': True, 'status': 'Postponed'}))
        self.assertTrue(fresh.final({'status': 'Final/OT'}))
        self.assertTrue(fresh.final({'state': {'status': 'post'}}))
        self.assertFalse(fresh.final({'status': 'not started'}))
        self.assertFalse(fresh.final({}))

    def test_date_claim_release_and_cooldown(self):
        now = time.time()
        for i, day in enumerate([DAY, YESTERDAY, '2026-12-29', '2027-01-01']):
            event = dict(ROW, id=str(i), espnEventId=str(i), date=day)
            self.repo.put_scores(day, 'NBA', [event])
        self.assertEqual([x['date'] for x in self.due()], [DAY, YESTERDAY])
        target = self.due()[0]
        self.assertTrue(self.repo.claim_event(target['canonicalEventKey'], 'worker', lease_seconds=90, now=now))
        self.assertEqual([x['date'] for x in self.due()], [YESTERDAY])
        self.repo.release_event_claim(target['canonicalEventKey'], 'worker')
        self.repo.set_event_discovery(DAY, 'NBA', '0', 'SEARCHED_EMPTY', {}, retry_at=now+12*3600)
        self.assertEqual([x['date'] for x in self.due(now+180)], [YESTERDAY])
        self.assertEqual([x['date'] for x in self.due(now+602)], [DAY, YESTERDAY])

    def test_worker_one_uses_existing_lease_before_archive(self):
        class Finished(BaseException):
            pass
        self.repo.put_scores(DAY, 'NBA', [ROW])
        clock = Mock(wraps=time)
        clock.sleep.side_effect = [None, Finished()]
        with (patch.object(server, 'time', clock),
              patch.object(server, '_history_schedule_sync_today', return_value=DAY),
              patch.object(server, '_history_green_worker_enabled', return_value=(True,'')),
              patch.object(server, '_history_background_status', return_value={'canWork':True}),
              patch.object(self.repo, 'green_gap_summary') as archive,
              patch.object(server, '_history_discover_event', return_value={'bestTier':'green'}) as discover,
              self.assertRaises(Finished)):
            server.history_green_gap_worker(1)
        archive.assert_not_called()
        discover.assert_called_once()
        self.assertTrue(discover.call_args.kwargs['fresh_pass'])
        self.assertFalse(discover.call_args.kwargs['allow_search_rescue'])
        self.assertEqual(discover.call_args.args[:2], (DAY, 'NBA'))
        self.assertEqual(len(self.due()), 1)  # The worker released its lease.

    def test_official_recap_precedes_clips_and_survives_empty_refresh(self):
        self.repo.put_scores(DAY, 'NBA', [ROW])
        def clip(idx, title, duration):
            return {'id': idx, 'headline': title, 'duration': duration,
                    'links': {'source': {'href': f'https://a.espncdn.com/{idx}.mp4'}}}
        clips = [clip(i, 'Wembanyama dunk vs. Charlotte Hornets', 12) for i in range(14)]
        clips.append(clip(21, 'San Antonio Spurs vs. Charlotte Hornets Game Highlights', 194))
        package = {'header': {'id': ROW['id']}, 'videos': clips}
        with patch.object(server, '_espn_fetch_json', return_value=package), \
             patch.object(server, '_history_validate_native_asset', side_effect=lambda x: dict(x, nativeValidated=True)) as probe, \
             patch.object(server, '_official_youtube_history_activity_results') as activity, \
             patch.object(server, '_official_youtube_history_day_search_results') as paid, \
             patch.object(server, '_historical_youtube_web_results') as web:
            result = server._history_discover_event(DAY, 'NBA', ROW, fresh_pass=True)
            self.assertEqual(result['bestTier'], 'green', result.get('errors'))
            self.assertLessEqual(probe.call_count, 4)
            self.assertTrue(probe.call_args_list[0].args[0]['mediaUrl'].endswith('/21.mp4'))
            activity.assert_not_called()
            paid.assert_not_called()
            web.assert_not_called()
            self.assertFalse(self.due(time.time()+7200))
            package['videos'] = []
            server._history_discover_event(DAY, 'NBA', ROW, fresh_pass=True, force=True)
            plan = server._history_day_ribbon_plans(DAY, {'NBA':[ROW]})
            self.assertEqual(plan['NBA:'+ROW['id']]['catalogTier'], 'GREEN')

    def test_reject_nonfinal_and_wrong_game_and_retry_later(self):
        with patch.object(server, '_espn_fetch_json', return_value={'header':{'id':'other'}}) as fetch, \
             patch.object(server, '_official_youtube_history_activity_results', return_value=[]) as activity, \
             patch.object(server, '_official_youtube_history_day_search_results') as paid:
            blocked = dict(ROW, completed=False, state={'status':'pre'})
            self.assertEqual(server._history_discover_event(DAY, 'NBA', blocked, fresh_pass=True)['state'], 'NOT_FINAL')
            fetch.assert_not_called()
            result = server._history_discover_event(DAY, 'NBA', ROW, fresh_pass=True, allow_search_rescue=False)
            self.assertEqual(result['state'], 'PENDING_RECENT_MEDIA')
            self.assertFalse(result['playable'])
            self.assertLessEqual(result['nextRetryAt'], time.time()+600)
            activity.assert_called_once()
            paid.assert_not_called()

    def test_empty_recent_activity_refreshes_while_archive_reuses_cache(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(server, 'YOUTUBE_CACHE_DIR', Path(tmp)), \
             patch.object(server, 'read_youtube_key', return_value='fixture'), \
             patch.object(server, '_history_schedule_sync_today', return_value=DAY), \
             patch.object(server, 'youtube_fetch_json', return_value={'items':[]}) as fetch:
            for day in (DAY,'2026-12-01'):
                server._official_youtube_activity_cache_path('NBA',day).write_text(json.dumps({'savedAt':time.time()-610,'data':[]}))
                server._official_youtube_day_activity_catalog('NBA', day)
                server._official_youtube_day_activity_catalog('NBA', day)
            self.assertEqual(fetch.call_count, 1)


class Budgets(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)

    def test_api_and_repair_count_one_reservation_and_share_the_ceiling(self):
        gateway = YouTubeGateway(state_file=self.path/'youtube_gateway_state.json',search_limit=2)
        repair = YouTubeGateway(state_file=self.path/'media-repair-youtube-state.json',search_limit=2)
        self.assertEqual(gateway.budget_status()['used'], 0)
        self.assertFalse((self.path / 'youtube-search-budget.sqlite3').exists())
        url = 'https://www.googleapis.com/youtube/v3/search?part=snippet'
        with (patch.object(server, 'YOUTUBE_GATEWAY', gateway),
              patch.object(server, 'HISTORY_YOUTUBE_BUDGET_FILE', self.path/'history_youtube_budget.json'),
              patch('sbb.youtube_gateway.urlopen', side_effect=lambda *a, **kw: io.BytesIO(b'{}')) as calls):
            server._history_youtube_budget_take('recent')
            with gateway.day_search('recent'):
                gateway.fetch_json(url)
            self.assertEqual(repair.budget_status()['used'], 1)
            repair.fetch_json(url)
            with self.assertRaises(YouTubeRateLimited):
                gateway.fetch_json(url)
            self.assertEqual(calls.call_count, 2)
            self.assertEqual(gateway.budget_status()['remaining'], 0)

    def test_atomic_reservations_cross_workers(self):
        def spend(flag):
            ledger = SearchBudget(self.path, 10)
            return ledger.transaction(DAY, time.time(), reserve=flag)['admitted']
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            self.assertEqual(sum(pool.map(spend, [False]*18)), 6)
            self.assertEqual(sum(pool.map(spend, [True]*15)), 4)
        self.assertFalse(spend(False))
        self.assertTrue(SearchBudget(self.path, 10).transaction('2027-01-01', time.time(), reserve=False)['admitted'])

    def test_shared_cooldown_isolates_validation_and_cheap_activity(self):
        main = YouTubeGateway(state_file=self.path / 'youtube_gateway_state.json', search_limit=10)
        repair = YouTubeGateway(state_file=self.path / 'media-repair-youtube-state.json', search_limit=10)
        exc = HTTPError('https://www.googleapis.com/youtube/v3/search', 403, 'quota',
                        {}, io.BytesIO(b'{"error":{"errors":[{"reason":"quotaExceeded"}]}}'))
        repair._mark_http_failure('search', exc)
        with patch('sbb.youtube_gateway.urlopen') as upstream:
            with self.assertRaises(YouTubeRateLimited):
                main.fetch_json('https://www.googleapis.com/youtube/v3/search?part=snippet')
            upstream.assert_not_called()
            self.assertTrue(main.operation_available('videos'))
            self.assertTrue(main.operation_available('activities'))
            self.assertTrue(main.operation_available('playlistitems'))

    def test_legacy_budget_and_recent_reserve(self):
        self.path.joinpath('history_youtube_budget.json').write_text(json.dumps({'date':DAY,'used':6}))
        ledger = SearchBudget(self.path, 10)
        self.assertFalse(ledger.transaction(DAY, time.time(), reserve=False)['admitted'])
        self.assertTrue(ledger.transaction(DAY, time.time(), reserve=True)['admitted'])

    def test_highlightly_retry_header_and_restart(self):
        gate = HighlightlyGate(self.path / 'cooldown.json')
        request = Request('https://provider.invalid/highlights')
        upstream = Mock(side_effect=HTTPError(request.full_url, 429, 'rate', {'Retry-After':'2700'}, None))
        with self.assertRaises(HTTPError):
            gate.open(upstream, request, 5)
        gate = HighlightlyGate(gate.path)
        self.assertGreater(gate.seconds(), 2690)
        with self.assertRaises(HTTPError):
            gate.open(upstream, request, 5)
        upstream.assert_called_once()

    def test_zero_remaining_uses_cache_without_more_calls(self):
        gate = HighlightlyGate(self.path / 'cooldown.json')
        upstream = Mock(return_value=Mock(headers={'x-ratelimit-requests-remaining':'0'}))
        gate.open(upstream, Request('https://provider.invalid/'), 5)
        with patch.object(server,'HIGHLIGHTLY_GATE',gate), patch.object(server,'read_key',return_value='test'), \
             patch.object(server,'read_cached',return_value=({'data':[{'id':1}]},1)), patch.object(server,'urlopen') as call:
            self.assertEqual(server._prewarm_highlightly_call('nba','matches',DAY,force=True), {'data':[{'id':1}]})
            call.assert_not_called()


if __name__ == '__main__':
    unittest.main()
