"""Legacy whole-video tiers are projected on read, never backfilled at startup."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import sys
import os
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
if __name__ == "__main__":
    os.environ["SBB_RELEASE_STANDBY"] = "1"

from sbb.history_repository import HistoryRepository


DAY = "2026-11-08"


class ArchiveTierTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "history.sqlite3"
        self.repo = HistoryRepository(self.db)
        self.repo.put_scores(DAY, "NFL", [dict(scoreEventId="101", completed=True,
                                               awayTeam={"name": "Buffalo Bills"},
                                               homeTeam={"name": "New York Jets"})])

    def test_whole_video_audit_requires_reclassification(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {
                'SBB_STATE_DIR':temp,'SBB_RELEASE_STANDBY':'1'}), patch('threading.Thread.start'):
            (Path(temp)/'cache').mkdir()
            import media_audit_service as audit
        self.assertEqual(audit._tier(dict(recapTier="gold", title="Full Game Highlights", durationSeconds=180)), "green")
        self.assertEqual(audit._tier(dict(recapTier="gold", title="Touchdown", durationSeconds=16)), "blue")

    def insert(self, duration, title):
        item = dict(scoreEventId="101", recapTier="gold", commentaryLikely=True,
                    commentaryConfidence=0.99, title=title, youtubeId="A2345678901",
                    verifiedPlayable=True, durationSeconds=duration, validationState="VERIFIED")
        self.assertEqual(self.repo.put_event_media(DAY, "NFL", "101", [item]), 1)
        self.assertEqual(item["recapTier"], "gold")  # The caller's object is untouched.

    def stored(self):
        with closing(sqlite3.connect(self.db)) as db:
            return db.execute("SELECT asset_json FROM history_source_media").fetchone()[0]

    def simulate_pre_upgrade(self):
        # Recreate the legacy claim only in this disposable database.
        self.repo.set_event_discovery(DAY, "NFL", "101", "VERIFIED",
                                      dict(discoveryVersion=15, qualityComplete=True,
                                           catalogComplete=True, bestTier="gold"))
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE history_source_media SET asset_json=json_set(asset_json, '$.recapTier','gold')")
            db.execute("UPDATE history_day SET media_json=(SELECT json_array(json(asset_json)) FROM history_source_media)")

    def test_both_write_and_read_paths_preserve_playable_recap_without_gold(self):
        self.insert(210, "Bills at Jets Game Recap")
        self.assertEqual(json.loads(self.stored())["recapTier"], "green")
        self.simulate_pre_upgrade()
        raw = self.stored()
        self.assertEqual(json.loads(raw)["recapTier"], "gold")
        for assets in (self.repo.event_media(DAY, "NFL", "101"),
                       self.repo.ribbon_media_for_date(DAY)["NFL:101"],
                       self.repo.get_league(DAY, "NFL")["media"],
                       self.repo.get_league(DAY, "NFL", prefer_catalog=False)["media"]):
            self.assertEqual(assets[0]["recapTier"], "green")
            self.assertTrue(assets[0]["verifiedPlayable"])
        for record in (self.repo.get_event(DAY, "NFL", "101"),
                       self.repo.event_state_map_for_date(DAY)["NFL:101"]):
            self.assertFalse(record["discovery"]["qualityComplete"])
            self.assertNotEqual(record["discovery"].get("bestTier"), "gold")
        report = self.repo.audit_catalog(current_discovery_version=15)
        self.assertEqual(report["rows"][0]["effectiveStatus"], "COVERAGE_COMPLETE")
        self.assertEqual(report["summary"]["tiers"]["gold"], 0)
        self.assertEqual(self.repo.audit_catalog(best_tier="gold")["total"], 0)
        self.assertEqual(self.repo.audit_catalog(best_tier="green")["total"], 1)
        self.assertEqual(self.repo.green_gap_summary()["workTotal"], 0)
        self.assertEqual(self.repo.media_objective_summary()["nflQuickGames"], 1)
        self.assertEqual(raw, self.stored())

    def test_legacy_extended_claim_still_leaves_quick_objective_open(self):
        self.insert(720, "Bills at Jets Game Highlights")
        self.simulate_pre_upgrade()
        gap = self.repo.green_gap_events(current_discovery_version=16)
        self.assertEqual([x["bestTier"] for x in gap], ["extended"])
        self.assertEqual(self.repo.green_gap_summary()["purpleOnly"], 1)
        sources = {"NFL": [dict(key=kind, version=1, objective=kind) for kind in ("quick", "extended")]}
        pending = self.repo.source_enrichment_events(sources, floor_date=DAY, today=DAY)
        self.assertEqual([s["key"] for s in pending[0]["pendingSources"]], ["quick"])
        summary = self.repo.source_enrichment_summary(sources, floor_date=DAY, today=DAY)
        self.assertEqual(summary["remaining"], 1)

    def test_clip_without_recap_evidence_does_not_count_as_coverage(self):
        self.insert(45, "Bills at Jets touchdown")
        self.simulate_pre_upgrade()
        self.assertEqual(self.repo.audit_catalog()["rows"][0]["bestTier"], "blue")
        self.assertEqual(self.repo.green_gap_summary()["blueOnly"], 1)
        self.assertEqual(self.repo.green_gap_summary()["coverageComplete"], 0)


if __name__ == "__main__":
    unittest.main()
