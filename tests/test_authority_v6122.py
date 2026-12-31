"""Media authority must not monopolize SQLite or override a playback failure."""
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
HOME = tempfile.TemporaryDirectory()
os.environ.update(HOME=HOME.name, SBB_STATE_DIR=HOME.name, SBB_CANONICAL_SHADOW_ENABLED="0")
from sbb.history_repository import HistoryRepository
from sbb import media_authority_v5117 as authority


class AuthorityTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.repo = HistoryRepository(Path(work.name) / 'history.sqlite3')
        authority._ensure_lock_table(self.repo)
        self.db = self.repo._connect()
        self.addCleanup(self.db.close)

    def seed(self, n=1, league="NHL"):
        self.db.executemany("""INSERT INTO history_catalog_event
            (canonical_event_key,league,event_id,event_date) VALUES(?,?,?,'2026-12-31')""",
            [(f"{league}:{i}", league, str(i)) for i in range(n)])
        self.db.executemany("""INSERT INTO history_source_media
            (asset_key,scope,validation_state,canonical_url,asset_json) VALUES(?,'GAME','VERIFIED',
            'https://example.org/m','{"mediaUrl":"https://example.org/m"}')""",
            [(f"a{i}",) for i in range(n)])
        self.db.executemany("""INSERT INTO history_event_media
            (canonical_event_key,asset_key,association_state,association_confidence,association_method)
            VALUES(?,?,'ASSIGNED',0.99,'PROVIDER_EVENT_ID')""",
            [(f"{league}:{i}", f'a{i}') for i in range(n)])
        self.db.commit()

    def lock(self):
        return dict(self.db.execute("SELECT * FROM history_event_media_lock").fetchone())

    def test_unchanged_bootstrap_and_restore_never_open_writer(self):
        self.seed(65)
        self.assertEqual(authority.bootstrap_existing_locks(self.repo), 65)
        self.assertEqual(authority._restore_locked_links(self.repo), 65)
        baseline = self.lock()
        version = self.db.execute('PRAGMA data_version').fetchone()[0]
        with patch.object(self.repo, '_connect', side_effect=AssertionError('unnecessary write')):
            self.assertEqual(authority.bootstrap_existing_locks(self.repo), 0)
            self.assertEqual(authority._restore_locked_links(self.repo), 0)
        self.assertEqual(baseline, self.lock())
        self.assertEqual(version, self.db.execute('PRAGMA data_version').fetchone()[0])

    def test_multiple_pages_are_bounded_and_recheck_inside_writer(self):
        self.seed(71)
        seen = []
        original = authority._apply_page
        def page(repo, candidates, apply, ids, scope):
            seen.append(len(ids))
            if len(seen) == 1:
                # Simulate a separate service reporting failed playback in
                # the interval between selection and acquiring the writer.
                self.db.execute("UPDATE history_source_media SET runtime_state='FAILED' WHERE asset_key='a0'")
                self.db.commit()
            return original(repo, candidates, apply, ids, scope)
        with patch.object(authority, '_apply_page', page):
            self.assertEqual(authority.bootstrap_existing_locks(self.repo), 70)
        self.assertEqual(seen, [32, 32, 7])
        self.assertFalse(self.db.execute("SELECT 1 FROM history_event_media_lock WHERE asset_key='a0'").fetchone())

    def test_reconfirm_preserves_lock_and_bootstrap_never_downgrades_it(self):
        self.seed()
        authority.bootstrap_existing_locks(self.repo)
        first = self.lock()
        authority._lock_eligible(self.repo, canonical_key='NHL:0', asset_key='a0', reason='RUNTIME_PLAY_CONFIRMED')
        second = self.lock()
        self.assertEqual(second['locked_at'], first['locked_at'])
        self.assertGreaterEqual(second['last_confirmed_at'], first['last_confirmed_at'])
        self.assertIn('RUNTIME_PLAY_CONFIRMED', second['lock_reason'])
        self.assertEqual(authority.bootstrap_existing_locks(self.repo), 0)
        self.assertEqual(second, self.lock())

    def test_missing_or_demoted_links_restored_only_after_failed_veto_clears(self):
        self.seed()
        authority.bootstrap_existing_locks(self.repo)
        self.db.execute('DELETE FROM history_event_media')
        self.db.execute("UPDATE history_source_media SET scope='OTHER',runtime_state='FAILED'")
        self.db.commit()
        self.assertEqual(authority._restore_locked_links(self.repo), 0)
        self.assertEqual(authority.lock_summary(self.repo), dict(locks=1, games=1, runtimeFailed=1))
        self.assertFalse(self.repo.event_media('2026-12-31','NHL','0',include_failed=False))
        self.assertFalse(self.db.execute("SELECT 1 FROM history_event_media").fetchone())
        self.db.execute("UPDATE history_source_media SET runtime_state='PLAYED'")
        self.db.commit()
        self.assertEqual(authority._restore_locked_links(self.repo), 1)
        row = self.db.execute("SELECT * FROM history_event_media").fetchone()
        self.assertEqual(row['association_method'], 'V5117_LOCKED_VERIFIED_MEDIA')
        self.assertEqual(row['association_state'], 'ASSIGNED')
        self.assertTrue(self.repo.event_media('2026-12-31','NHL','0')[0]['verifiedPlayable'])
        self.db.execute("UPDATE history_source_media SET catalog_state='QUARANTINED',quarantine_reason='stale'")
        self.db.commit()
        self.assertEqual(authority._restore_locked_links(self.repo), 1)
        self.assertEqual(row['updated_at'], self.db.execute("SELECT updated_at FROM history_event_media").fetchone()[0])
        self.assertEqual(tuple(self.db.execute("SELECT catalog_state,quarantine_reason FROM history_source_media").fetchone()),
                         ('ASSIGNED',''))

    def test_weak_unsafe_and_unverified_links_stay_unlocked(self):
        self.seed(5, 'LLWS2026')
        self.db.execute("UPDATE history_event_media SET association_confidence=.5 WHERE asset_key='a0'")
        self.db.execute("UPDATE history_event_media SET association_method='V4721_DATABASE_AUTHORITY_RESTORE' WHERE asset_key='a1'")
        self.db.execute("UPDATE history_event_media SET association_method='CROSS_EVENT_ASSET_CONFLICT' WHERE asset_key='a2'")
        self.db.execute("UPDATE history_source_media SET validation_state='CANDIDATE' WHERE asset_key='a3'")
        self.db.execute("UPDATE history_source_media SET canonical_url='',asset_json='{}' WHERE asset_key='a4'")
        self.db.commit()
        self.assertEqual(authority.bootstrap_existing_locks(self.repo), 0)

    def test_malformed_transport_does_not_abort_other_candidates(self):
        self.seed(2)
        self.db.execute("UPDATE history_source_media SET canonical_url='',asset_json='incomplete' WHERE asset_key='a0'")
        self.db.commit()
        self.assertEqual(authority.bootstrap_existing_locks(self.repo), 1)
        self.assertEqual(self.lock()['asset_key'], 'a1')

    def test_busy_retry_releases_process_lock(self):
        self.seed()
        waiting = threading.Event()
        resume = threading.Event()
        result = []
        def retry(_seconds):
            waiting.set()
            resume.wait(3)
        self.db.execute('BEGIN IMMEDIATE')
        try:
            with patch.object(authority, 'time') as clock:
                clock.monotonic.return_value = 1
                clock.time.return_value = 11
                clock.sleep.side_effect = retry
                writer = threading.Thread(target=lambda: result.append(authority.bootstrap_existing_locks(self.repo)))
                writer.start()
                self.assertTrue(waiting.wait(2))
                self.assertTrue(self.repo._lock.acquire(timeout=1))
                self.repo._lock.release()
                self.db.rollback()
                resume.set()
                writer.join(3)
        finally:
            self.db.rollback()
            resume.set()
        self.assertEqual(result, [1])

    def test_diagnostics_do_not_wait_for_repo_writer(self):
        self.seed()
        authority.bootstrap_existing_locks(self.repo)
        authority._restore_locked_links(self.repo)
        result = []
        def read():
            result.extend([authority.lock_summary(self.repo)['locks'],
                           authority.bootstrap_existing_locks(self.repo),
                           authority._restore_locked_links(self.repo)])
        with self.repo._lock:
            worker = threading.Thread(target=read)
            worker.start()
            worker.join(2)
            self.assertEqual(result, [1, 0, 0])


if __name__ == '__main__':
    unittest.main()
