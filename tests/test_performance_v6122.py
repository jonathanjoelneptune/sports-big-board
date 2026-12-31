"""Bounded startup, SQLite maintenance and focused-date work on a private fixture."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
STATE = tempfile.TemporaryDirectory()
os.environ.update(SBB_STATE_DIR=STATE.name, HOME=STATE.name, SBB_CANONICAL_SHADOW_ENABLED="0")
import server
from sbb import backend_snapshot_v523 as inspector, database_authority, day_state
from sbb import runtime_path_repair_v4720 as legacy
from sbb.history_repository import HistoryRepository


class Performance(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.repo = HistoryRepository(Path(work.name) / 'history.sqlite3')

    def test_listener_needs_valid_schema_but_never_sweeps_the_archive(self):
        with patch.object(server, 'HISTORY_REPOSITORY', self.repo), \
             patch.object(server, 'ThreadingHTTPServer') as bind, \
             patch.object(self.repo, 'catalog_integrity', side_effect=AssertionError), \
             patch.object(self.repo, 'repair_relationships', side_effect=AssertionError):
            self.assertIs(server._bind_history_http(), bind.return_value)
            with closing(self.repo._connect()) as db:
                db.execute('DROP TABLE history_day')
            with self.assertRaises(sqlite3.OperationalError):
                server._bind_history_http()
            bind.assert_called_once()

    def test_completed_migration_skips_source_and_day_scans(self):
        self.repo.set_catalog_meta("database_authority_recovery_version", str(database_authority.RECOVERY_VERSION))
        with patch.object(database_authority, 'diagnose', side_effect=AssertionError):
            self.assertTrue(database_authority.recover(self.repo)['skipped'])

    def test_release_does_not_lock_a_clean_catalog_or_overwrite_concurrent_work(self):
        with patch.object(self.repo, '_connect', side_effect=AssertionError):
            self.assertEqual(self.repo.release_rebuild_pending_events(20), 0)
        original = self.repo._connect
        with closing(original()) as db:
            db.executemany("""INSERT INTO history_catalog_event
                   (canonical_event_key, league, event_id, event_date, discovery_json, next_retry_at)
                   VALUES (?, 'NBA', ?, '2026-12-30', ?, 1234)""",
                [(f'NBA:{i}', str(i), '{"rebuildState":"PENDING_CURRENT_DISCOVERY"}') for i in range(54)])
            db.commit()
        def concurrent_write():
            with closing(original()) as db:
                db.execute("""UPDATE history_catalog_event SET discovery_json='{"discoveryVersion":20}'
                              WHERE canonical_event_key='NBA:53'""")
                db.commit()
            return original()
        with patch.object(self.repo, '_connect', side_effect=concurrent_write) as writes:
            self.assertEqual(self.repo.release_rebuild_pending_events(20), 53)
            self.assertEqual(writes.call_count, 2)
        with closing(self.repo._read_connect()) as db:
            self.assertEqual(db.execute("""SELECT canonical_event_key FROM history_catalog_event
                                          WHERE next_retry_at=1234""").fetchone()[0], 'NBA:53')

    def test_recovery_lookup_does_not_contend_for_writer(self):
        done = threading.Event()
        def lookup():
            result = legacy.restore_special_event_links(self.repo)
            if result['restored'] == 0:
                done.set()
        with self.repo._lock:
            reader = threading.Thread(target=lookup)
            reader.start()
            self.assertTrue(done.wait(2))
        reader.join(2)
        with closing(self.repo._connect()) as db:
            db.executemany("INSERT INTO history_source_media(asset_key,scope) VALUES(?,'DAY_LEAGUE')",
                           [(f'asset{i}',) for i in range(66)])
            db.commit()
        batches = legacy._recovery_batches(self.repo, 'asset_key',
                                          "FROM history_source_media s WHERE scope='DAY_LEAGUE'")
        self.assertEqual([len(rows) for _, rows in batches], [32, 32, 2])
        self.assertEqual(legacy.restore_silver_collection_links(self.repo)['restored'], 0)

    def test_snapshot_reads_one_global_header_and_keeps_interactive_summaries(self):
        with closing(self.repo._connect()) as db:
            db.executemany("""INSERT INTO history_catalog_event
                (canonical_event_key,league,event_id,event_date) VALUES(?,'NHL',?,'2026-12-30')""",
                [(f'NHL:{i}', str(i)) for i in range(503)])
            db.executemany("""INSERT INTO history_source_media
                 (asset_key, scope, validation_state, runtime_state, canonical_url, asset_json)
                 VALUES (?, 'GAME', 'VERIFIED', ?, ?, ?)""",
                 [('a', 'PLAYED', 'https://example.org/game', '{"mediaUrl":"https://example.org/game"}'),
                  ('b', 'UNKNOWN', '', '{"youtubeId":"example1234"}'),
                  ('c', 'FAILED', 'https://example.org/bad', '{"mediaUrl":"https://example.org/bad"}')])
            db.executemany("""INSERT INTO history_event_media
                (canonical_event_key,asset_key,association_state) VALUES (?,?,'ASSIGNED')""",
                [('NHL:1','a'), ('NHL:501','b'), ('NHL:502','c')])
            db.commit()
        traced = []
        connect = self.repo._read_connect
        def reader():
            db = connect()
            db.set_trace_callback(lambda sql: traced.append(sql) if 'verifiedAssets' in sql else None)
            return db
        fixture = SimpleNamespace(HISTORY_REPOSITORY=self.repo)
        with patch.object(self.repo, '_read_connect', side_effect=reader):
            first = inspector._audit_page(fixture, 0)
            last = inspector._audit_page(fixture, 500)
        self.assertEqual(len(traced), 1)
        self.assertEqual(len(first['rows']) + len(last['rows']), 503)
        self.assertEqual(first['summary']['verifiedAssets'], 2)
        self.assertEqual(first['summary']['runtimeFailedAssets'], 1)
        self.assertEqual(self.repo.audit_catalog(offset=500)['summary']['verifiedAssets'], 2)

    def test_focus_polling_uses_live_ttl_and_expires(self):
        day = '2026-12-31'
        fake = SimpleNamespace(_history_schedule_sync_today=lambda: day)
        with patch.object(day_state.registry, 'subscribe'):
            engine = day_state.DayStateEngine(fake, store=object())
        engine.cache[day] = {'summary': {'live': 2}}
        runs = []
        with patch.object(day_state, 'time') as clock:
            for tick in range(60):
                clock.time.return_value = tick + 100
                engine.focus(day, seconds=30)
                engine._schedule_hot_days(tick + 100)
                if engine.queue:
                    runs.append(tick)
                    engine.queued.remove(engine.queue.popleft())
        self.assertEqual(runs, [0, 15, 30, 45])
        engine._schedule_hot_days(200)
        self.assertFalse(engine.focus_dates or engine.focus_due)

    def test_diagnostic_summary_cold_and_warm_are_read_only(self):
        state = {}
        with patch.object(server, 'HISTORY_OPERATOR_SNAPSHOT_STATE', state), \
             patch.object(server.HISTORY_REPOSITORY, 'summary', side_effect=AssertionError):
            self.assertTrue(server._history_served_summary()['pending'])
            state['dbSummary'] = {'events': 17}
            outgoing = server._history_served_summary()
            self.assertEqual(outgoing['events'], 17)
            outgoing['events'] = 0
            self.assertEqual(state['dbSummary']['events'], 17)

    def test_background_tick_favors_live_claims_and_defers_contended_scans(self):
        # Stop after one operator loop, using an isolated instance for writes.
        def sleep(delay):
            if delay == server.HISTORY_OPERATOR_SNAPSHOT_INTERVAL:
                raise StopIteration
        with patch.object(server, 'HISTORY_REPOSITORY', self.repo), \
             patch.object(server, 'HISTORY_OPERATOR_SNAPSHOT_STATE', {}), \
             patch.object(server, 'time', SimpleNamespace(time=server.time.time,
                 perf_counter=server.time.perf_counter, sleep=sleep)), \
             patch.object(self.repo, 'active_event_claims', return_value=[]) as live, \
             patch.object(self.repo, 'summary', return_value={}) as summary, \
             patch.object(self.repo, 'association_integrity_summary') as extra:
            with self.repo.background_scan, self.assertRaises(StopIteration):
                server.history_operator_snapshot_worker()
            live.assert_called_once()
            summary.assert_not_called()
            with self.assertRaises(StopIteration):
                server.history_operator_snapshot_worker()
            summary.assert_called_once()
            extra.assert_not_called()


if __name__ == '__main__':
    unittest.main()
