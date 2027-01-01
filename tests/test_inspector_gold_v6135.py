"""Legacy whole-video Gold labels must not survive an Inspector restart."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_inspector_v6125 as fixtures
from sbb import backend_snapshot_v523 as snap
from sbb import history_repository


class GoldCheckpointTests(unittest.TestCase):
    setUp = fixtures.Inspector.setUp
    seed = fixtures.Inspector.seed
    build = fixtures.Inspector.build

    def legacy(self, i, seconds):
        with closing(self.repo._connect()) as db, db:
            db.execute("UPDATE history_source_media SET asset_json=? WHERE asset_key=?",
                       (json.dumps(dict(mediaUrl=f"https://example.invalid/{i}",
                                        title="Game Recap", recapTier="gold", durationSeconds=seconds)),
                        f"m:{i}"))

    def restart(self):
        snap._CACHE.clear()
        self.assertTrue(snap._load_disk())
        return snap._payload({"limit": ["500"]})

    def assert_restart(self, previous):
        restored = self.restart()
        self.assertEqual(restored, dict(previous, snapshotAgeSeconds=restored["snapshotAgeSeconds"]))

    def test_initial_and_overlay_claims_refresh_once_without_losing_other_edits(self):
        self.seed()
        self.legacy(1, 185)  # Predates creation of the change tracker.
        with patch.object(history_repository, "_whole_video", side_effect=lambda item: item):
            self.build()
            checkpoint = snap._SNAPSHOT_PATH.read_bytes()
            self.legacy(2, 710)
            with closing(self.repo._connect()) as db, db:
                db.execute("UPDATE history_source_media SET runtime_state='FAILED' WHERE asset_key='m:3'")
                db.execute("DELETE FROM history_event_media WHERE asset_key='m:4'")
                db.execute("DELETE FROM history_catalog_event WHERE event_id='4'")
            self.assertEqual(self.build()["summary"]["best"]["gold"], 2)

        with patch.object(self.repo, "_read_connect", side_effect=AssertionError):
            visible = self.restart()
            self.assertEqual(visible["snapshotRows"], 204)
            self.assertEqual(visible["summary"], self.repo._audit_summary(visible["rows"], 204))
            self.assertEqual(snap._payload({"bestTier": ["gold"]})["total"], 0)
            self.assertEqual(visible["summary"]["qualityCompleteGames"], 0)
        with patch.object(snap, "_persist", side_effect=AssertionError), \
             patch.object(self.repo, "_inspector_assets", wraps=self.repo._inspector_assets) as scan:
            corrected = self.build()
            self.assertEqual(snap._STATE["scanMode"], "changes")
            self.assertEqual(snap._STATE["scannedRows"], 2)
            self.assertEqual(scan.call_count, 1)
            self.assertEqual(set(scan.call_args.args[1]), {"NHL:1", "NHL:2"})
            rows = {r["eventId"]: r for r in corrected["rows"]}
            self.assertEqual(rows["1"]["bestTier"], "green")
            self.assertEqual(rows["2"]["bestTier"], "extended")
            self.assertEqual(rows["3"]["verifiedAssetCount"], 0)
            self.assertNotIn("4", rows)
            self.assertEqual(corrected["summary"], self.repo._audit_summary(corrected["rows"], 206))
            self.assert_restart(corrected)
            self.build()
            self.assertEqual(snap._STATE["scannedRows"], 0)
        self.assertEqual(checkpoint, snap._SNAPSHOT_PATH.read_bytes())

    def test_stamp_fallback_refreshes_unverified_gold_when_tracking_unavailable(self):
        self.seed()
        self.legacy(9, 120)
        with closing(self.repo._connect()) as db, db:
            db.execute("UPDATE history_source_media SET validation_state='CANDIDATE' WHERE asset_key='m:9'")
        with patch.object(history_repository, "_whole_video", side_effect=lambda item: item):
            before = self.build()
            self.assertEqual(before["summary"]["best"]["gold"], 0)
        self.assertEqual(self.restart()["total"], 206)
        with patch.object(self.repo, "inspector_revisions", side_effect=sqlite3.OperationalError):
            corrected = self.build()
        self.assertEqual(snap._STATE["scanMode"], "stamps")
        self.assertEqual(snap._STATE["hydratedRows"], 1)
        event = next(r for r in corrected["rows"] if r["eventId"] == "9")
        self.assertFalse(event["tiers"]["gold"])
        self.assertEqual(len(event["tiers"]["green"]), 1)
        self.assert_restart(corrected)

    def test_concurrent_deletion_and_failed_refresh_never_expose_legacy_row(self):
        self.seed(3)
        self.legacy(1, 200)
        with patch.object(history_repository, "_whole_video", side_effect=lambda item: item):
            self.build()
        self.assertEqual(self.restart()["total"], 2)
        with closing(self.repo._connect()) as db, db:
            db.execute("DELETE FROM history_event_media WHERE asset_key='m:1'")
            db.execute("DELETE FROM history_catalog_event WHERE event_id='1'")
        with patch.object(snap, "_persist_overlay", side_effect=OSError("temporary error")):
            self.assertFalse(snap._build(self.server))
        self.assertEqual(snap._payload({})["summary"]["best"]["gold"], 0)
        fixed = self.build()
        self.assertEqual(snap._STATE["scannedRows"], 1)
        self.assertEqual(fixed["total"], 2)
        self.assert_restart(fixed)


if __name__ == "__main__":
    unittest.main()
