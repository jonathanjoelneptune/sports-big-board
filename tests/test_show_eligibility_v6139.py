"""Exercise the real hosted worker and its public snapshot without app startup."""
from datetime import datetime, timezone
import importlib
from pathlib import Path
import sys
import tempfile
from types import ModuleType
import unittest
from unittest.mock import patch

pkg = ModuleType("_show_eligibility")
pkg.__path__ = [str(Path(__file__).resolve().parents[1] / "sbb")]
with patch.dict(sys.modules, {pkg.__name__: pkg}):
    hosted = importlib.import_module(pkg.__name__ + ".hosted_roundups")

NOW = 1800000000
VID = "abcde_12345"
DAY = "2026-11-09"
STAMP = datetime.fromtimestamp(NOW, timezone.utc).isoformat()
GAME = dict(league="NBA", canonicalEventKey="NBA:10", eventId="10", date=DAY,
            away="Chicago Bulls", home="Portland Trail Blazers", completed=True)
EPISODE = dict(id=VID, snippet=dict(title="NBA Nightly Recap | November 9, 2026",
               channelId=hosted._CHANNELS["NBA"], publishedAt=DAY + "T23:59:00Z",
               description="0:00 Bulls at Trail Blazers\n2:12 Standings"),
               status=dict(privacyStatus="public", uploadStatus="processed", embeddable=True),
               contentDetails=dict(duration="PT4M"))
CLIP = "NBA:10:0:132"


class ShowPlayback(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.worker = hosted.HostedRoundups(tmp.name, "unused", load_events=lambda *_: [GAME],
            fetch=lambda *_: self.fail("Viewer requests must not call YouTube"),
            can_poll=lambda: True, reviews_path="unused")
        self.worker._seeds = {}

    def project(self, item=EPISODE, review=None):
        row = hosted._metadata(item, "NBA", NOW)
        self.worker._cache = {"videos": {VID: {"at": NOW, "row": row}}}
        records = self.worker._project(NOW, {})
        self.worker._snapshot = True, records, {VID: review or {}}

    def read(self, now=NOW):
        with patch.object(hosted.time, "time", return_value=now):
            return self.worker.payload(DAY)

    def test_owner_permission_requires_no_gold_review(self):
        self.project()
        payload = self.read()
        episode, = payload["episodes"]
        chapter, = episode["chapters"]
        for item in [episode, chapter]:
            self.assertEqual(item["playback"]["status"], "eligible")
            self.assertEqual(item["playback"]["checkedAt"], STAMP)
            self.assertFalse(item["verifiedPlayable"])
            self.assertFalse(any(k.startswith("_") for k in item))
        self.assertFalse(chapter["narrationVerified"])
        self.assertNotIn("recapTier", chapter)
        for section in ["episodes", "chapters"]:
            self.assertEqual(payload["status"]["playbackCounts"][section]["eligible"], 1)

    def test_live_expiration_and_clock_rollback(self):
        self.project(review={"episode": dict(checkedAt=STAMP, playedThrough=True)})
        for offset, expected in [(86400, "stale"), (-1, "unknown"), (86399, "eligible")]:
            episode, = self.read(NOW + offset)["episodes"]
            self.assertEqual(episode["playback"]["status"], expected)
            self.assertEqual(episode["verifiedPlayable"], expected == "eligible")
            self.assertEqual(episode["chapters"][0]["playback"]["status"], expected)

    def test_provider_and_seed_exclusions(self):
        for value, expected in [(False, "blocked"), (None, "unknown")]:
            self.project(dict(EPISODE, status=dict(EPISODE["status"], embeddable=value)))
            self.assertEqual(self.read()["episodes"][0]["playback"]["status"], expected)
        self.worker._seeds = {VID: {"embedBlocked": True}}
        self.project()
        self.assertEqual(self.read()["episodes"][0]["chapters"][0]["playback"]["status"], "blocked")
        self.project(dict(EPISODE, status=dict(EPISODE["status"], privacyStatus="private")))
        self.assertEqual(self.read()["episodes"], [])

    def test_limited_permission_and_operator_decisions(self):
        approved = dict(checkedAt=STAMP, playedThrough=True, narration=True, gameFootage=True, outcome=True)
        review = {"chapters": {CLIP: approved}, "episode": approved}
        details = dict(EPISODE["contentDetails"], regionRestriction={"allowed": ["US"]})
        self.project(dict(EPISODE, contentDetails=details), review)
        episode, = self.read()["episodes"]
        self.assertEqual(episode["playback"]["status"], "device")
        self.assertFalse(episode["verifiedPlayable"])
        self.assertFalse(episode["chapters"][0]["verifiedPlayable"])
        self.project(review=review)
        self.assertEqual(self.read()["episodes"][0]["chapters"][0]["recapTier"], "gold")
        review["chapters"][CLIP] = {"revoked": True}
        episode, = self.read()["episodes"]
        self.assertEqual(episode["chapters"][0]["playback"]["status"], "revoked")
        self.assertEqual(episode["playback"]["status"], "eligible")
        review["episode"] = {"revoked": True}
        review["chapters"].clear()
        episode, = self.read()["episodes"]
        self.assertEqual(episode["playback"]["status"], "revoked")
        self.assertEqual(episode["chapters"][0]["playback"]["status"], "revoked")
        review["disabled"] = True
        self.assertEqual(self.read()["episodes"], [])


if __name__ == "__main__":
    unittest.main()
