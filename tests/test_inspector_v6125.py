"""Bounded Inspector refreshes on a real SQLite WAL database, without network."""
from contextlib import closing
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
home = tempfile.TemporaryDirectory()
os.environ.update(HOME=home.name, SBB_STATE_DIR=home.name, SBB_CANONICAL_SHADOW_ENABLED='0')
from sbb import backend_snapshot_v523 as snap
from sbb import database_authority as authority
from sbb.history_repository import HistoryRepository


class Inspector(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.repo = HistoryRepository(Path(work.name) / "history.sqlite3")
        self.server = SimpleNamespace(HISTORY_REPOSITORY=self.repo, HISTORY_DISCOVERY_VERSION=15,
                                      CLIENT_ACTIVITY_STATE={}, _history_worker_beat=Mock())
        for patcher in (
            patch.object(snap, '_SNAPSHOT_PATH', Path(work.name) / 'snapshot.gz'),
            patch.object(snap, '_CACHE', {'rows': [], 'base': {}, 'generatedAt': 0, 'total': 0}),
            patch.dict(snap._STATE, ready=False, building=False, lastError=''),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def seed(self, count=207):
        with closing(self.repo._connect()) as db, db:
            db.executemany("""INSERT INTO history_catalog_event
                (canonical_event_key,league,event_id,event_date) VALUES(?, 'NHL', ?, ?)""",
                [(f'NHL:{i}', str(i), '2026-12-31' if i < 50 else '2026-12-30') for i in range(count)])
            db.executemany("""INSERT INTO history_source_media
                (asset_key,scope,validation_state,canonical_url,asset_json) VALUES(?,'GAME','VERIFIED',?,?)""",
                [(f'm:{i}', f'https://example.invalid/{i}',
                  json.dumps({'mediaUrl': f'https://example.invalid/{i}', 'recapTier':'green'})) for i in range(count)])
            db.executemany("""INSERT INTO history_event_media
                (canonical_event_key,asset_key,association_state) VALUES(?,?,'ASSIGNED')""",
                [(f'NHL:{i}',f'm:{i}') for i in range(count)])

    def build(self):
        self.assertTrue(snap._build(self.server), snap._STATE['lastError'])
        return snap._payload({'limit':['500']})

    def test_bounded_queries_reuse_unchanged_assets_and_count_all_pages(self):
        self.seed()
        read = self.repo._read_connect
        queries = []
        def trace():
            db = read()
            db.set_trace_callback(queries.append)
            return db
        with patch.object(self.repo, '_read_connect', side_effect=trace), \
             patch.object(self.repo, '_hydrate_asset', wraps=self.repo._hydrate_asset) as hydrate:
            first = self.build()
            self.assertEqual(first['summary']['greenCoverageGames'], 207)
            self.assertEqual(first['summary']['verifiedAssets'], 207)
            self.assertEqual(first['summary']['best']['green'], 207)
            self.assertEqual(hydrate.call_count, 207)
            self.assertEqual(len([q for q in queries if 'e.rowid AS rid' in q]), 3)
            self.assertFalse(any('verifiedAssets' in q or ' OFFSET ' in q for q in queries))
            assets = [q for q in queries if 'link_updated' in q]
            self.assertEqual(len(assets), 3)
            with closing(read()) as db:
                plans = [row[3] for row in db.execute('EXPLAIN QUERY PLAN '+assets[0])]
            self.assertTrue(any('SEARCH em' in x and 'idx_event_media_event' in x for x in plans), plans)
            self.assertFalse(any('SCAN s' in x or 'idx_source_media_scope' in x for x in plans), plans)
            hydrate.reset_mock()
            with patch.object(snap, '_persist', side_effect=AssertionError):
                second = self.build()
            hydrate.assert_not_called()
            self.assertEqual(first['rows'], second['rows'])
            self.assertEqual(snap._STATE['reusedRows'], 207)
        self.assertEqual(first['rows'], self.repo.audit_catalog(limit=500,current_discovery_version=15)['rows'])

    def test_export_never_repeats_catalog_scans_to_fetch_another_page(self):
        self.seed(505)
        with patch.object(self.repo, 'audit_catalog', wraps=self.repo.audit_catalog) as pages:
            self.assertEqual(len(self.repo.audit_export_rows()), 505)
            self.assertEqual(pages.call_count, 2)
            self.assertTrue(all(not call.kwargs['include_global_summary'] for call in pages.call_args_list))
        with patch.object(self.repo, '_audit_catalog_fullscan', wraps=self.repo._audit_catalog_fullscan) as scans:
            self.assertEqual(len(self.repo.audit_export_rows(best_tier='green')), 505)
            scans.assert_called_once()

    def test_failure_deletion_replacement_and_new_game(self):
        self.seed()
        self.build()
        # Use a separate connection as the media audit process does.
        with closing(self.repo._connect()) as db, db:
            db.execute("UPDATE history_source_media SET runtime_state='FAILED' WHERE asset_key='m:1'")
            db.execute("DELETE FROM history_event_media WHERE asset_key='m:2'")
            db.execute("DELETE FROM history_catalog_event WHERE event_id='3'")
            db.execute("UPDATE history_event_media SET asset_key='m:2' WHERE asset_key='m:4'")
            db.execute("INSERT INTO history_catalog_event(canonical_event_key,league,event_id,event_date) VALUES('NBA:0','NBA','0','2026-12-31')")
        result=self.build()
        summary=result['summary']
        self.assertEqual(summary['games'],207)
        self.assertEqual(summary['verifiedAssets'],204)
        self.assertEqual(summary['runtimeFailedAssets'],1)
        self.assertEqual(summary['greenCoverageGames'],204)
        self.assertEqual(summary['noVerifiedMediaGames'],3)
        rows={x['canonicalEventKey']:x for x in result['rows']}
        self.assertNotIn('NHL:3',rows)
        self.assertEqual(rows['NHL:4']['tiers']['green'][0]['assetKey'],'m:2')
        self.assertEqual(rows['NHL:1']['bestTier'],'none')
        self.assertEqual(rows['NHL:2']['assetCount'],0)
        self.assertEqual(snap._STATE['hydratedRows'],4)
        self.assertEqual(snap._payload({'league':['NBA']})['total'],1)

    def test_persist_restart_and_periodic_full_replay(self):
        self.seed(9)
        before=self.build()
        snap._CACHE.clear()
        self.assertTrue(snap._load_disk())
        self.assertEqual(self.build()['rows'],before['rows'])
        self.assertEqual(snap._STATE['hydratedRows'],0)
        with closing(self.repo._connect()) as db, db:
            db.execute("UPDATE history_source_media SET updated_at=1 WHERE asset_key='m:0'")
        self.build()
        self.assertEqual(snap._STATE['hydratedRows'],1)
        snap._CACHE['fullAt']=time.time()-24*3600
        self.build()
        self.assertEqual(snap._STATE['hydratedRows'],9)

    def test_old_snapshot_remains_on_error_and_continuous_activity_cannot_starve_build(self):
        self.seed(55)
        before=self.build()
        with patch.object(self.repo,'inspector_batch',side_effect=RuntimeError('read failed')):
            self.assertFalse(snap._build(self.server))
        self.assertEqual(snap._payload({})['rows'], before['rows'])
        self.server.CLIENT_ACTIVITY_STATE['lastMedia']=time.time()
        with self.repo._lock, self.repo.background_scan:
            self.assertEqual(self.build()['total'],55)
        self.assertFalse(snap._STATE['lastError'])

    def test_archive_read_releases_lock_and_does_not_follow_a_growing_table(self):
        self.seed(210)
        pages = authority._source_windows(self.repo,'SELECT s.asset_key FROM history_source_media s WHERE 1=1')
        self.assertEqual(len(next(pages)),192)
        self.assertFalse(self.repo.background_scan.locked())
        with closing(self.repo._connect()) as db, db:
            db.execute("INSERT INTO history_source_media(asset_key) VALUES('new')")
        self.assertEqual([len(p) for p in pages], [18])


if __name__ == '__main__':
    unittest.main()
