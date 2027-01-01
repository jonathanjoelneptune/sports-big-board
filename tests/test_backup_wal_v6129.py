"""Exercise a real independent WAL commit between SQLite backup steps."""
from contextlib import closing
from functools import partial
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'cloud' / 'vm'))
import backup_state as backup
sys.path.pop(0)


class BackupWALTests(unittest.TestCase):
    def test_progress_crosses_old_cutoff_but_still_has_a_deadline(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(backup.time, 'monotonic') as clock:
            clock.return_value = 0
            check = backup.CopyProgress(Path(tmp))
            for i in range(1, 13):
                clock.return_value = i * 60
                check(0, 100 - i, 100)
            clock.return_value = backup.COPY_LIMIT
            with self.assertRaisesRegex(backup.Failure, 'copy_timed_out'):
                check(0, 10, 100)

    def test_busy_or_repeated_pages_do_not_reset_progress(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(backup.time, 'monotonic') as clock:
            clock.return_value = 0
            check = backup.CopyProgress(Path(tmp))
            check(0, 50, 100)
            clock.return_value = backup.STALL_LIMIT - 1
            check(0, 95, 100)
            check(0, 50, 100)
            clock.return_value = backup.STALL_LIMIT
            with self.assertRaisesRegex(backup.Failure, 'copy_stalled'):
                check(5, 50, 100)

    def test_mid_copy_commit_stays_live_but_outside_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp).resolve() / 'history.sqlite3'
            dest = source.with_name('snapshot.sqlite3')
            with closing(sqlite3.connect(source, timeout=0)) as writer:
                writer.execute('PRAGMA page_size=4096')
                self.assertEqual(writer.execute('PRAGMA journal_mode=WAL').fetchone(), ('wal',))
                writer.execute('CREATE TABLE scores (points INTEGER)')
                writer.execute('INSERT INTO scores VALUES (27)')
                writer.execute('CREATE TABLE payload (data BLOB)')
                writer.execute('INSERT INTO payload VALUES (zeroblob(?))', (6 * backup.MIB,))
                writer.commit()
                committed = False

                class InterleavedConnection(sqlite3.Connection):
                    def backup(self, target, *, progress, **kwargs):
                        def on_step(status, remaining, total):
                            nonlocal committed
                            if not committed and 0 < remaining < total:
                                writer.execute('INSERT INTO scores VALUES (42)')
                                writer.commit()
                                committed = True
                            progress(status, remaining, total)

                        return super().backup(target, progress=on_step, **kwargs)

                connect = partial(sqlite3.connect, factory=InterleavedConnection)
                with patch.object(backup.sqlite3, 'connect', connect):
                    backup.copy_db(source, dest)
                self.assertTrue(committed, 'no intermediate SQLite backup step')
                self.assertEqual(writer.execute('SELECT * FROM scores ORDER BY points').fetchall(),
                                 [(27,), (42,)])
                self.assertEqual(writer.execute('PRAGMA journal_mode').fetchone(), ('wal',))
            with closing(sqlite3.connect(dest)) as snapshot:
                self.assertEqual(snapshot.execute('SELECT * FROM scores').fetchall(), [(27,)])


if __name__ == '__main__':
    unittest.main()
