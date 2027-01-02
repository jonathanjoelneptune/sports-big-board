"""Offline hosted upload pagination, recovery, matching and budget tests."""
from datetime import datetime
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sbb import hosted_roundups as hosted


DAY = "2026-12-06"
VID = "DemoShow123"
CORE = dict(hosted._CHANNELS, ESPN=hosted.ESPN)


class HostedArchive(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.now = datetime.fromisoformat("2026-12-09T11:00:00+00:00").timestamp()
        self.active = True
        clock = patch.object(hosted.time, "time", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        sources = patch.dict(hosted._UPLOADS, CORE, clear=True)
        sources.start()
        self.addCleanup(sources.stop)
        self.show = dict(id=VID, contentDetails=dict(duration="PT15M"),
                         snippet=dict(channelId=hosted.ESPN, publishedAt="2026-12-07T04:30:00Z",
                                      title="NFL Reaction | SC with SVP",
                                      description="NFL Week 13\n0:00 Texans vs. Steelers\n2:44 Interview"),
                         status=dict(privacyStatus="public", uploadStatus="processed", embeddable=True))
        self.game = dict(league="NFL", eventId="100", canonicalEventKey="NFL:100", completed=True,
                         date=DAY, season=2026, week=13, away="Houston Texans", home="Pittsburgh Steelers")
        self.calls = []
        self.pages = {None: dict(items=[{}] * 50, nextPageToken="opaque-2"),
                      "opaque-2": dict(items=[dict(snippet=self.show["snippet"], contentDetails=dict(videoId=VID))],
                                       nextPageToken="opaque-3"),
                      "opaque-3": dict(items=[])}
        self.results = [self.show]
        self.restart()

    def restart(self):
        self.worker = hosted.HostedRoundups(
            self.root, self.root / "no-seeds", load_events=lambda *args: [self.game],
            fetch=self.fetch, can_poll=lambda: self.active, load_silver=lambda day: [],
            reviews_path=self.root / "no-reviews")

    def fetch(self, endpoint, params):
        self.calls.append((endpoint, params))
        if endpoint == "channels":
            return dict(items=[dict(id=c, contentDetails=dict(relatedPlaylists=dict(uploads=c)))
                               for c in params["id"].split(",")])
        if endpoint == "playlistItems":
            if params["playlistId"] != hosted.ESPN:
                return dict(items=[])
            result = self.pages[params.get("pageToken")]
        elif endpoint == "videos":
            result = self.results
        else:
            raise AssertionError(endpoint)
        if isinstance(result, Exception):
            raise result
        return dict(items=result) if isinstance(result, list) else result

    def tick(self, hours=1):
        self.now += hours * 3600
        self.worker.refresh()
        return self.worker.payload(DAY, "game", "NFL")

    def tokens(self):
        return [p["pageToken"] for endpoint, p in self.calls if "pageToken" in p]

    def test_recent_first_resume_and_revoke(self):
        self.assertFalse(self.tick(0)["episodes"])
        self.assertEqual([k for k, _ in self.calls], ["channels"] + ["playlistItems"] * 3)
        self.restart()
        page = self.tick()
        self.assertEqual(self.tokens(), ["opaque-2"])
        self.assertEqual(page["status"]["archiveCallsToday"], 2)
        self.assertNotIn("opaque-", json.dumps(page))
        [show] = page["episodes"]
        [clip] = show["chapters"]
        self.assertEqual((clip["canonicalEventKey"], clip["startSeconds"], clip["endSeconds"]),
                         ("NFL:100", 0, 164))
        self.assertFalse(clip["verifiedPlayable"] or clip["narrationVerified"])
        self.assertNotIn("recapTier", clip)
        self.restart()
        self.tick()
        self.tick()
        self.assertEqual(self.tokens(), ["opaque-2", "opaque-3"])
        self.results = []  # no longer available, even though the playlist still has the same title
        self.assertFalse(self.tick(10)["episodes"])
        self.assertEqual(self.calls[-1][0], "videos")

    def test_archive_failure_isolated_and_resumable_after_retry_after(self):
        self.tick(0)
        error = RuntimeError("private provider message")
        error.retry_at = self.now + 4 * 3600
        self.results = error
        status = self.tick()["status"]
        self.assertEqual((status["archiveFailures"], status["failures"], status["paused"]), (1, 0, False))
        self.assertNotIn(str(error), self.worker._path.read_text())
        self.restart()
        self.results = [self.show]
        self.tick(2)
        self.assertEqual(self.tokens(), ["opaque-2"])
        self.assertTrue(self.tick()["episodes"])
        self.assertEqual(self.tokens(), ["opaque-2", "opaque-2"])

    def test_pressure_and_budget_keep_cursor_for_later(self):
        self.tick(0)
        self.active = False
        self.tick()
        self.active = True
        self.worker._cache["calls"] = 92
        status = self.tick()["status"]
        self.assertEqual(status["callsToday"], 95)
        self.assertFalse(self.tokens())
        page = self.tick(22)  # just after the next Pacific midnight reset
        self.assertTrue(page["episodes"])
        self.assertEqual(page["status"]["archivePagesToday"], 1)
        self.assertEqual(self.tokens(), ["opaque-2"])

    def test_invalid_token_and_foreign_channel_fail_closed(self):
        self.pages["opaque-2"]["nextPageToken"] = "https://other.invalid/secret"
        self.show["snippet"]["channelId"] = "foreign"
        self.tick(0)
        self.assertFalse(self.tick()["episodes"])
        self.tick()
        self.assertNotIn("other.invalid", self.worker._path.read_text())
        self.assertEqual(self.tokens(), ["opaque-2"])

    def test_depth_limit_and_cooldown_keep_cyclic_tokens_bounded(self):
        self.pages["opaque-3"]["nextPageToken"] = "opaque-2"
        with patch.object(hosted, "_ARCHIVE_PAGES", 3):
            self.tick(0)
            self.tick()
            self.tick()
            self.restart()
            self.tick()
            self.assertEqual(self.tokens(), ["opaque-2", "opaque-3"])
            self.tick(23)
            self.tick()
            self.assertEqual(self.tokens(), ["opaque-2", "opaque-3", "opaque-2"])

    def test_upgrade_preserves_call_count_and_pending_throttle(self):
        self.worker._path.parent.mkdir()
        old = dict(version=1, videos={}, day="2026-12-09", calls=20, failures=1,
                   uploads={"NFL": CORE["NFL"]}, channelsAt=self.now, next=self.now + 7200)
        self.worker._path.write_text(json.dumps(old))
        self.tick(0)
        self.tick()
        self.assertFalse(self.calls)
        status = self.tick()["status"]
        self.assertEqual(status["callsToday"], 24)
        self.assertEqual(self.calls[0][0], "channels")
        self.assertFalse(self.tokens())

    def test_rotation_and_daily_archive_ceiling(self):
        self.now -= 3 * 3600  # Pacific midnight
        hosted._UPLOADS.update({f"feed{i}": f"channel{i}" for i in range(6)})
        for i in range(3, 30):
            self.pages[f"opaque-{i}"] = dict(items=[], nextPageToken=f"opaque-{i + 1}")
        self.pages["opaque-11"]["items"] = [dict(snippet=self.show["snippet"],
                                                contentDetails=dict(videoId="DemoShow456"))]
        by_hour = []
        for hour in range(24):
            before = len(self.calls)
            if hour == 4:
                self.restart()
            status = self.tick(int(hour > 0))["status"]
            latest = [p["playlistId"] for k, p in self.calls[before:] if k == "playlistItems" and "pageToken" not in p]
            self.assertLessEqual(len(latest), 3)
            by_hour.append(latest)
        self.assertCountEqual(by_hour[0], CORE.values())
        for hour in range(1, 24):
            self.assertTrue(set(CORE.values()) <= set(by_hour[hour - 1] + by_hour[hour]))
        self.assertEqual(set(sum(by_hour[:10], [])), set(hosted._UPLOADS.values()))
        self.assertEqual(status["archiveCallsToday"], 12)
        self.assertLessEqual(status["callsToday"], 96)
        self.assertEqual(self.tokens(), [f"opaque-{i}" for i in range(2, 12)])

    def test_one_page_limits_standalone_games_and_deduplicates(self):
        self.tick(0)
        ids = [f"DemoGame{i:03}" for i in range(8)]
        title = "Jets vs. Bruins | NHL Highlights | December 6, 2026"
        self.pages[None] = dict(items=[dict(snippet=dict(title=title), contentDetails=dict(videoId=vid))
                                       for vid in [ids[0], *ids]])
        found, _ = self.worker._playlist("NHL", hosted.ESPN)
        self.assertEqual(list(found), ids[:3])


if __name__ == "__main__":
    unittest.main()
