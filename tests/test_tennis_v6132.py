"""Exercise a real resolver with local tournament data, no network or workers."""
from contextlib import nullcontext
from datetime import date
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import Mock, patch

pkg = types.ModuleType("sbb")
pkg.__path__ = [str(Path(__file__).resolve().parents[1] / "sbb")]
with patch.dict(sys.modules, {"sbb": pkg}):
    from sbb import integrity_lane_v523 as lane
    from sbb import tennis_game_center as gc

FETCH = gc._fetch_json
DAY = "2026-09-06"
TODAY = date(2026, 9, 7)
GAME = dict(eventId="a", date=DAY, away="Taylor East", home="Alex West", status="SCHEDULED")
COMP = dict(name="Open", id="OPEN", events=[GAME])


def match(mid="m", day=DAY, names=("Taylor East", "Alex West")):
    return dict(id=mid, date=day + "T20:00:00Z", status={"type": {"completed": True}},
                competitors=[dict(displayName=names[0], score="2", homeAway="away"),
                             dict(displayName=names[1], score="0", homeAway="home")])


def tournament(rows):
    return {"events": [{"name": "Open", "groupings": [{"competitions": rows}]}]}


def resolve(event=GAME):
    return gc._resolve_match(COMP, lane._shell(event), DAY, event)


class TennisDeadline(unittest.TestCase):
    def setUp(self):
        self.now = 100
        self.enterContext(patch.object(gc.time, "monotonic", side_effect=lambda: self.now))
        for d in (gc._BOARD_CACHE, gc._BOARD_INFLIGHT, lane._RESULT_RETRY, lane._GC_LAST_TRY):
            self.enterContext(patch.dict(d, clear=True))
        self.enterContext(patch.dict(lane._STATE))
        self.enterContext(patch.object(lane, "_local_today", return_value=TODAY))
        self.server = types.SimpleNamespace(_history_worker_beat=Mock())
        self.fetch = self.enterContext(patch.object(gc, "_fetch_json", return_value={}))

    def test_archive_dates_filtered_before_similarity_and_index_reused(self):
        unrelated = [match(str(i), "2026-08-01") for i in range(1000)]
        payload = tournament(unrelated + [match()])
        self.fetch.side_effect = lambda url, timeout: payload if "/atp/" in url else {}
        with patch.object(gc, "_person_similarity", wraps=gc._person_similarity) as sim, \
             patch.object(gc, "_walk_scoreboard", wraps=gc._walk_scoreboard) as walk:
            row = resolve()
            row["match"]["id"] = "changed-by-caller"
            self.assertEqual(resolve()["match"]["id"], "m")
            self.assertEqual(sim.call_count, 8)
            self.assertEqual(walk.call_count, 2)  # one pass per board
            self.assertEqual(self.fetch.call_count, 2)
        self.assertEqual(len(gc._flatten_scoreboard(gc._scoreboard("atp", DAY), "atp")), 1001)
        self.assertEqual(sum(map(len, gc._BOARD_CACHE[("atp", DAY)]["byDate"].values())), 1)

    def test_neighbor_rescue_and_explicit_id_still_date_scoped(self):
        def provider(url, timeout):
            if "dates=20260905" in url:
                return tournament([match("good", "2026-09-05", ("Alex West", "Taylor East"))])
            return tournament([match("too-old", "2026-09-04")])
        self.fetch.side_effect = provider
        event = dict(GAME, espnMatchId="too-old")
        resolved = resolve(event)
        self.assertEqual(resolved["match"]["id"], "good")
        self.assertEqual(lane._apply_final(event, resolved)["awayScore"], 0)

    def test_partial_index_not_published_and_interactive_can_retry(self):
        self.fetch.return_value = tournament([match(str(i)) for i in range(80)])
        original = gc._walk_scoreboard
        def costly(*args):
            for row in original(*args):
                self.now += 1
                yield row
        with patch.object(gc, "_walk_scoreboard", side_effect=costly), gc.background_lookup(101):
            with self.assertRaises(gc.LookupDeferred):
                resolve()
        self.assertNotIn("byDate", gc._BOARD_CACHE[("atp", DAY)])
        self.assertFalse(gc._BOARD_INFLIGHT)
        self.assertEqual(resolve()["match"]["id"], "0")

    def test_slow_stream_stops_between_chunks_and_releases_request(self):
        response = Mock()
        def read_chunk(size):
            self.now += 1
            return b'{"events":'
        response.read1.side_effect = read_chunk
        self.fetch.side_effect = FETCH
        with patch.object(gc, "urlopen", return_value=nullcontext(response)), \
             gc.background_lookup(100.5), self.assertRaises(gc.LookupDeferred):
            resolve()
        response.read1.assert_called_once()
        response.read.assert_not_called()
        self.assertFalse(gc._BOARD_CACHE)
        self.assertFalse(gc._BOARD_INFLIGHT)

    def test_interactive_waiter_can_retry_an_interrupted_background_fetch(self):
        key = ("atp", DAY)
        waiter = gc._BOARD_INFLIGHT[key] = Mock()
        def owner_defers(timeout):
            gc._BOARD_INFLIGHT.pop(key)
            return True
        waiter.wait.side_effect = owner_defers
        self.fetch.return_value = tournament([match()])
        self.assertEqual(resolve(dict(GAME, espnMatchId="m"))["match"]["id"], "m")
        self.fetch.assert_called_once()
        self.assertEqual(self.fetch.call_args.kwargs["timeout"], 5)
        self.assertFalse(gc._BOARD_INFLIGHT)

    def test_waiter_shares_only_remaining_time(self):
        waiter = Mock()
        waiter.wait.side_effect = lambda duration: setattr(self, "now", self.now + duration)
        gc._BOARD_INFLIGHT[("atp", DAY)] = waiter
        with gc.background_lookup(100.25), self.assertRaises(gc.LookupDeferred):
            resolve()
        waiter.wait.assert_called_once_with(0.25)
        self.assertIs(gc._BOARD_INFLIGHT[("atp", DAY)], waiter)
        self.fetch.assert_not_called()

    def test_slow_provider_defers_without_losing_earlier_final_or_counting_miss(self):
        comp = dict(COMP, events=[dict(GAME, espnMatchId="m"), dict(GAME, eventId="b")])
        def provider(url, timeout):
            if "/atp/" in url:
                return tournament([match()])
            self.now += timeout
            raise TimeoutError()
        self.fetch.side_effect = provider
        with patch.object(lane, "_tennis_competitions", return_value=[comp]), \
             patch.object(lane, "_RESULT_SECONDS", 2), \
             patch.object(lane, "_save_results", return_value=1) as save:
            lane._result_cycle(self.server)
        self.assertEqual(self.fetch.call_count, 2)
        self.assertEqual(self.fetch.call_args.kwargs["timeout"], 2)
        self.assertEqual(set(save.call_args.args[2]), {"a"})
        self.assertFalse(gc._BOARD_INFLIGHT)
        status = lane.diagnostics()
        self.assertTrue(status["resultBudgetExpired"])
        self.assertEqual((status["resultAttempts"], status["resultDeferred"]), (1, 1))
        self.assertEqual(list(lane._RESULT_RETRY.values()), [(0, self.now, self.now)])
        self.assertEqual(self.server._history_worker_beat.call_args.args[1], "integrity:idle")

    def test_warm_defer_does_not_cache_a_negative(self):
        comp = dict(COMP, events=[dict(GAME, status="FINAL")])
        with patch.object(lane, "_tennis_competitions", return_value=[comp]), \
             patch.object(gc, "peek_tennis_game_center", return_value=None), \
             patch.object(gc, "_tennis_game_center", side_effect=gc.LookupDeferred), \
             patch.object(gc, "_result_put") as save:
            lane._result_cycle(self.server)
        save.assert_not_called()
        self.assertTrue(lane.diagnostics()["resultBudgetExpired"])
        self.assertFalse(lane._GC_LAST_TRY)


if __name__ == "__main__":
    unittest.main()
