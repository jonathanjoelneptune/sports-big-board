"""Integrity and workload checks for transactional Inspector refreshes."""
from contextlib import closing
import gzip
import json
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_inspector_v6125 as fixtures
from sbb import backend_snapshot_v523 as snap


class Changes(unittest.TestCase):
    setUp = fixtures.Inspector.setUp
    seed = fixtures.Inspector.seed
    build = fixtures.Inspector.build

    def restart(self):
        snap._CACHE.clear()
        self.assertTrue(snap._load_disk())
        return snap._payload({'limit':['500']})

    def assertRestored(self, expected):
        # Age is computed at read time. A slow disk or busy runner can cross
        # the tenth-second boundary even for a byte-identical checkpoint.
        restored = self.restart()
        age = restored['snapshotAgeSeconds']
        self.assertGreaterEqual(age, expected['snapshotAgeSeconds'])
        self.assertEqual(restored, dict(expected, snapshotAgeSeconds=age))

    def test_dirty_only_replay_and_recovery_without_full_rewrite(self):
        self.seed()
        self.build()
        original = snap._SNAPSHOT_PATH.read_bytes()
        with closing(sqlite3.connect(self.repo.path)) as db, db:
            db.execute("UPDATE history_source_media SET runtime_state='FAILED' WHERE asset_key='m:1'")
            db.execute("DELETE FROM history_event_media WHERE asset_key='m:2'")
            db.execute("DELETE FROM history_catalog_event WHERE event_id='3'")
            db.execute("UPDATE history_catalog_event SET league='NBA' WHERE event_id='4'")
            db.execute("INSERT INTO history_catalog_event(canonical_event_key,league,event_id,event_date) VALUES('NFL:0','NFL','0','2026-11-30')")
        with patch.object(snap,'_persist',side_effect=AssertionError), \
             patch.object(self.repo,'_inspector_assets',wraps=self.repo._inspector_assets) as query:
            second = self.build()
            self.assertEqual(snap._STATE['scanMode'], 'changes')
            self.assertEqual(snap._STATE['scannedRows'],5)
            self.assertEqual(snap._STATE['hydratedRows'],4)
            self.assertEqual(query.call_count,1)
            self.assertEqual(set(query.call_args.args[1]),{'NHL:1','NHL:2','NHL:4','NFL:0'})
            self.assertEqual(second['summary'],self.repo._audit_summary(second['rows'], 207))
            self.assertRestored(second)
            with patch.object(self.repo,'_read_connect',side_effect=AssertionError), \
                 patch.object(snap,'_persist_overlay',side_effect=AssertionError):
                self.assertEqual(self.build()['rows'],second['rows'])
        with closing(sqlite3.connect(self.repo.path)) as db, db:
            db.execute("DELETE FROM history_catalog_event WHERE league IN ('NFL','NBA')")
        third = self.build()
        self.assertEqual(third['summary'],self.repo._audit_summary(third['rows'],205))
        self.assertRestored(third)
        self.assertEqual(original,snap._SNAPSHOT_PATH.read_bytes())

    def test_update_after_revision_read_is_not_lost(self):
        self.seed()
        self.build()
        read=self.repo.inspector_revisions
        def concurrent():
            revisions=read()
            with closing(self.repo._connect()) as db, db:
                db.execute("UPDATE history_source_media SET runtime_state='FAILED' WHERE asset_key='m:7'")
            return revisions
        with patch.object(self.repo,'inspector_revisions',side_effect=concurrent):
            self.assertEqual(self.build()['summary']['verifiedAssets'],207)
        self.assertEqual(self.build()['summary']['verifiedAssets'],206)
        self.assertEqual(snap._STATE['scannedRows'],1)

    def test_duplicate_writes_rollback_and_indexed_source_fanout(self):
        self.seed()
        self.build()
        with closing(self.repo._connect()) as db:
            plan=[r[3] for r in db.execute("EXPLAIN QUERY PLAN SELECT canonical_event_key FROM history_event_media WHERE asset_key='m:1' AND association_state='ASSIGNED'")]
            self.assertTrue(any('idx_event_media_asset' in line for line in plan),plan)
            db.execute("DELETE FROM history_catalog_event")
            db.rollback()
            db.execute("UPDATE history_event_media SET asset_key='m:1' WHERE asset_key='m:2'")
            db.commit()
            self.build()
            db.executemany("UPDATE history_source_media SET runtime_state=? WHERE asset_key='m:1'",
                           [('PLAYED',),('FAILED',),('PLAYED',),('FAILED',)])
            db.commit()
        result=self.build()
        self.assertEqual(snap._STATE['scannedRows'],2)
        self.assertEqual(result['summary']['verifiedAssets'],205)
        self.assertEqual(result['summary'],self.repo._audit_summary(result['rows'],207))

    def test_legacy_checkpoint_and_temporarily_busy_tracker(self):
        self.seed()
        first=self.build()
        with gzip.open(snap._SNAPSHOT_PATH,'rt') as fh:
            earlier=json.load(fh)
        for key in ('revisions','checkpointAt','profile'):
            earlier.pop(key)
        with gzip.open(snap._SNAPSHOT_PATH,'wt') as fh:
            json.dump(earlier,fh)
        self.assertRestored(first)
        with patch.object(self.repo,'inspector_revisions',side_effect=sqlite3.OperationalError):
            self.assertEqual(first['rows'], self.build()['rows'])
            self.assertEqual(snap._STATE['scanMode'],'stamps')
            self.assertEqual(snap._STATE['trackingError'],'OperationalError')
        self.build()
        self.assertEqual(snap._STATE['scanMode'],'stamps')
        self.assertEqual(self.restart()['rows'],first['rows'])
        self.build()
        self.assertEqual(snap._STATE['scanMode'],'changes')
        self.assertEqual(snap._STATE['scannedRows'],0)
        self.server.HISTORY_DISCOVERY_VERSION+=1
        self.build()
        self.assertEqual(snap._STATE['hydratedRows'],207)

    def test_lost_trigger_forces_recovery_of_changes_without_timestamps(self):
        self.seed()
        self.build()
        with closing(self.repo._connect()) as db, db:
            db.execute("DROP TRIGGER sbb_inspect_source_update")
            db.execute("UPDATE history_source_media SET asset_json=? WHERE asset_key='m:1'",
                       (json.dumps({'mediaUrl':'https://example.invalid/new','recapTier':'blue'}),))
        current=self.build()
        self.assertEqual(snap._STATE['scanMode'],'full')
        self.assertEqual(current['summary']['greenCoverageGames'],206)

    def test_overlay_transaction_failure_and_corruption_keep_complete_checkpoint(self):
        self.seed()
        first=self.build()
        with closing(self.repo._connect()) as db, db:
            db.execute("UPDATE history_source_media SET runtime_state='FAILED' WHERE asset_key IN ('m:2','m:3')")
        with patch.object(snap.gzip,'compress',side_effect=[b'partial',OSError('no space')]):
            self.assertFalse(snap._build(self.server))
        self.assertEqual(first,self.restart())
        self.assertEqual(self.build()['summary']['verifiedAssets'],205)
        with closing(self.repo._connect()) as db, db:
            db.execute("UPDATE history_source_media SET runtime_state='FAILED' WHERE asset_key='m:1'")
        self.assertEqual(self.build()['summary']['verifiedAssets'],204)
        snap._overlay_path().write_bytes(b'corrupt')
        self.assertEqual(self.restart()['summary']['verifiedAssets'],205)
        self.assertEqual(self.build()['summary']['verifiedAssets'],204)
        self.assertEqual(self.restart()['summary']['verifiedAssets'],204)

if __name__=='__main__':
    unittest.main()
