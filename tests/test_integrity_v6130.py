"""Real SQLite and competition stores, deterministic tennis provider and clock."""
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

# Load these modules without bootstrapping the board or its live threads.
pkg = types.ModuleType("sbb")
pkg.__path__ = [str(Path(__file__).resolve().parents[1] / "sbb")]
with patch.dict(sys.modules, {"sbb": pkg}):
    from sbb import integrity_lane_v523 as lane
    from sbb.history_repository import HistoryRepository

TODAY = date(2027, 1, 1)


def competition(count=24, cid="OPEN"):
    events = [dict(eventId=str(i), date=(TODAY - timedelta(days=i % 3 + 1)).isoformat(),
                   away="A Garcia", home="B Cook", status="SCHEDULED") for i in range(count)]
    return dict(id=cid, sportId="tennis", name="Open", type="SPECIAL_EVENT", events=events)


class Integrity(unittest.TestCase):
    def setUp(self):
        self.now = 1000
        self.comps = [competition()]
        self.server = types.SimpleNamespace(_history_worker_beat=Mock(),
                                            _history_background_status=lambda: {"canWork": True})
        for field in ("_STATE", "_RESULT_RETRY", "_GC_LAST_TRY", "_PLAYLIST_REGISTERED", "_PLAYLIST_LAST_KICK"):
            self.enterContext(patch.dict(getattr(lane, field)))
        self.enterContext(patch.object(lane, "_local_today", return_value=TODAY))
        self.enterContext(patch.object(lane, "_tennis_competitions", return_value=self.comps))
        self.enterContext(patch.object(lane.time, "monotonic", side_effect=lambda: self.now))
        self.resolve = self.enterContext(patch.object(lane.tennis_gc, "_resolve_match", return_value=None))
        # No test can reach an external provider, even on a regression.
        self.enterContext(patch.object(lane.tennis_gc, "_fetch_json", side_effect=AssertionError))
        self.enterContext(patch.object(lane.tennis_gc, "peek_tennis_game_center", return_value={}))

    def test_global_budget_oldest_attempt_fairness_and_heartbeats(self):
        self.comps.append(competition(4, "OPEN2"))
        for _ in range(7):
            lane._result_cycle(self.server)
            self.assertEqual(lane.diagnostics()["resultAttempts"], 4)
            self.now += 60
        seen = {(c.args[0]["id"], c.args[3]["eventId"]) for c in self.resolve.call_args_list}
        self.assertEqual(len(seen), 28)
        beats = self.server._history_worker_beat.call_args_list
        self.assertEqual(sum(c.args[1] == "integrity:checked" for c in beats), 28)
        self.assertEqual(beats[-1].args[1], "integrity:idle")

    def test_budget_checked_after_slow_provider(self):
        def slow(*args):
            self.now += 15
        self.resolve.side_effect = slow
        lane._result_cycle(self.server)
        self.assertEqual(self.resolve.call_count, 2)
        self.assertEqual(lane.diagnostics()["resultDeferred"], 22)

    def test_active_viewers_and_resource_pressure_keep_one_result_check(self):
        self.server._media_foreground_busy = lambda: True
        lane._result_cycle(self.server)
        self.server._media_foreground_busy = lambda: False
        for key in ("storagePressure", "resourcePressure"):
            self.server._history_background_status = lambda: {key: True}
            lane._result_cycle(self.server)
        self.assertEqual(self.resolve.call_count, 3)
        self.assertEqual(lane.diagnostics()["resultThrottled"], True)

    def test_progressive_retry_and_changed_participants(self):
        self.comps[:] = [competition(1)]
        for elapsed, calls in ((0, 1), (299, 1), (300, 2), (899, 2), (900, 3)):
            self.now = 1000 + elapsed
            lane._result_cycle(self.server)
            self.assertEqual(self.resolve.call_count, calls)
        self.comps[0]["events"][0]["away"] = "C Smith"
        lane._result_cycle(self.server)
        self.assertEqual(self.resolve.call_count, 4)
        self.assertEqual(len(lane._RESULT_RETRY), 1)

    def test_one_lookup_and_no_negative_warm_persisted(self):
        for ev in self.comps[0]["events"]:
            ev["status"] = "FINAL"
        shell = {"tennisGameCenter": {"state": "MATCH_NOT_RESOLVED"}}
        with patch.object(lane.tennis_gc, "_tennis_game_center", return_value=shell) as warm, \
             patch.object(lane.tennis_gc, "_result_put") as save:
            lane._result_cycle(self.server)
            warm.assert_called_once()
            save.assert_not_called()

    def test_expired_cache_entries_do_not_starve_untried_games(self):
        for ev in self.comps[0]["events"]:
            ev.update(status="FINAL", date=TODAY.isoformat())
        with patch.object(lane.tennis_gc, "_tennis_game_center", return_value=None) as warm:
            for _ in range(24):
                lane._result_cycle(self.server)
                self.now += 60
        self.assertEqual(len({c.args[1]["eventId"] for c in warm.call_args_list}), 24)

    def test_registration_coalesced_per_playlist_change_or_gap(self):
        comp = self.comps[0]
        comp["mediaSources"] = {"green": [{"url": "test"}]}
        with patch.object(lane.builder, "_register_media_sources", return_value=["id"]) as register:
            for _ in range(10):
                lane._ensure_playlists(self.server, comp, 1)
                self.now += 90
            register.assert_called_once_with(self.server, comp, force_crawl=True)
            lane._ensure_playlists(self.server, comp, 1)
            self.assertEqual(register.call_count, 2)
            comp["mediaSources"]["green"][0]["url"] = "new"
            lane._ensure_playlists(self.server, comp, 0)
            register.assert_called_with(self.server, comp, force_crawl=False)
            self.assertEqual(register.call_count, 3)
            self.server._history_background_status = lambda: {"storagePressure": True}
            self.now += 3601
            lane._ensure_playlists(self.server, comp, 1)
            self.assertEqual(register.call_count, 3)

    def test_bulk_read_only_counts_verified_nonfailed_events(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        repo = self.server.HISTORY_REPOSITORY = HistoryRepository(root / "games.db")
        comp = self.comps[0]
        for ev in comp["events"]:
            ev.update(status="FINAL", date=TODAY.isoformat())
        repo.put_scores(TODAY.isoformat(), "OPEN", comp["events"])
        with closing(repo._connect()) as db:
            for i, state in enumerate(("PLAYED", "FAILED")):
                db.execute("""INSERT INTO history_source_media(asset_key,scope,runtime_state,asset_json)
                              VALUES (?, 'GAME', ?, '{"mediaUrl":"video","verifiedPlayable":true}')""", (str(i), state))
                db.execute("INSERT INTO history_event_media(canonical_event_key,asset_key,association_state) VALUES (?,?,'ASSIGNED')",
                           ("OPEN:" + str(i), str(i)))
            db.commit()
        with patch.object(repo, "_read_connect", wraps=repo._read_connect) as connect:
            self.assertEqual(lane._recent_media_gaps(self.server, comp), 23)
            self.assertEqual(connect.call_count, 1)

    def test_only_changed_results_upserted_and_stale_snapshot_refused(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(lane.builder, "_STORE", root / "competition.json"))
        self.enterContext(patch.dict(sys.modules, {"sbb":pkg, "sbb.day_state":types.SimpleNamespace(_ENGINE=None)}))
        comp = self.comps[0]
        repo = self.server.HISTORY_REPOSITORY = HistoryRepository(root / "games.db")
        lane.builder._save([comp])
        self.server.HISTORY_LEAGUES = ()
        with patch.object(repo, "upsert_event", wraps=repo.upsert_event) as write:
            lane.builder._register_with_server(self.server, comp)
            self.assertEqual(write.call_count, 24)
            write.reset_mock()
            fixed = dict(comp["events"][0], status="FINAL")
            self.assertEqual(lane._save_results(self.server, comp, {"0": fixed}), 1)
            self.assertEqual(write.call_count, 1)
            self.assertEqual(len(lane.builder._find("OPEN")["events"]), 24)
            self.assertEqual(repo.catalog_event_count(league="OPEN"), 24)
            current = dict(comp, name="New operator title")
            lane.builder._save([current])
            self.assertEqual(lane._save_results(self.server, comp, {"0": fixed}), 0)
            self.assertEqual(lane.builder._find("OPEN")["name"], "New operator title")
            write.reset_mock()
            lane.builder._persist_event_reconciliation(self.server, current, current["events"])
            self.assertEqual(write.call_count, 24)


if __name__ == "__main__":
    unittest.main()
