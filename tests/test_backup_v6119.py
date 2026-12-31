"""Exercise real SQLite databases and simulated GCS. No network or VM required."""
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import json
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'cloud' / 'vm'))
import backup_state as backup
sys.path.pop(0)


class MemoryBucket(backup.PrivateBucket):
    def __init__(self):
        self.objects = {}

    def put(self, name, path):
        if name in self.objects:
            raise backup.Failure('upload_http_412')
        self.objects[name] = path.read_bytes()

    def _read(self, name, limit):
        yield self.objects[name]

    def get(self, name, path, limit):
        data = self.objects[name]
        if len(data) > limit:
            raise backup.Failure('unexpected_size')
        with path.open('xb') as stream:
            stream.write(data)


def database(path):
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE scores (points integer)")
        db.execute("INSERT INTO scores VALUES (27)")
        db.commit()


class BackupTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.state = Path(work.name).resolve()
        self.local = self.state / 'backups'
        self.history = self.state / 'cache' / 'history.sqlite3'
        self.history.parent.mkdir()
        self.games = self.history.with_name('game-centers.sqlite3')
        database(self.history)
        database(self.games)
        self.bucket = MemoryBucket()
        for fixture in (patch.dict(os.environ, {'SBB_CANONICAL_DB_PATH': ''}),
                        patch.object(backup.shutil, 'disk_usage',
                                     return_value=SimpleNamespace(free=4*1024**3, total=8*1024**3))):
            fixture.start()
            self.addCleanup(fixture.stop)

    def take(self, day=1, remote=True):
        with patch.object(backup, 'PrivateBucket', return_value=self.bucket), patch.object(backup, 'datetime') as dt:
            dt.now.return_value = datetime(2026, 1, day, tzinfo=timezone.utc)
            result = backup.backup(self.state, 'sbb-test' if remote else '')
        self.assertEqual(result, json.loads((self.state / 'backup-health.json').read_text()))
        return result

    def test_remote_restore_includes_wal_and_shadow_without_live_changes(self):
        database(self.state / 'canonical-shadow-v6.sqlite3')
        with closing(sqlite3.connect(self.history)) as writer:
            writer.execute('PRAGMA journal_mode=WAL')
            writer.execute('INSERT INTO scores VALUES (42)')
            writer.commit()
            writer.execute('INSERT INTO scores VALUES (99)')
            health = self.take()
            self.assertTrue(health['ok'], health)
            self.assertEqual(writer.execute('PRAGMA journal_mode').fetchone()[0], 'wal')
        self.assertTrue(health['remoteVerified'])
        self.assertEqual(health['status'], 'verified')
        self.assertTrue(list(self.bucket.objects)[-1].endswith('/manifest.json'))
        restored = self.state / 'drill'
        backup.restore(self.bucket, health['backupId'], restored)
        self.assertEqual({p.stem for p in restored.glob('*.sqlite3')}, set(backup.FAMILIES))
        with closing(sqlite3.connect(restored / 'history.sqlite3')) as db:
            self.assertEqual(db.execute('SELECT * FROM scores').fetchall(), [(27,), (42,)])
            self.assertEqual(db.execute('PRAGMA journal_mode').fetchone()[0], 'delete')
        with self.assertRaises(FileExistsError):
            backup.restore(self.bucket, health['backupId'], self.history.parent)

    def test_readback_stream_hash_with_space_for_one_copy_only(self):
        total = 50 * 1024**3
        one = self.history.stat().st_size + self.games.stat().st_size
        free = total // 5 + one + backup.MIB
        with patch.object(backup.shutil, 'disk_usage', return_value=SimpleNamespace(total=total, free=free)):
            self.assertTrue(self.take()['remoteVerified'])
        data = self.history.read_bytes()
        with patch.object(self.bucket, '_read', return_value=[data[:2],data[2:]]):
            self.bucket.verify('test', backup.describe(self.history))
        with patch.object(self.bucket, '_read', return_value=[b'X',data[1:]]):
            with self.assertRaisesRegex(backup.Failure, 'readback_mismatch'):
                self.bucket.verify('test', backup.describe(self.history))

    def test_remote_corruption_preserves_local_and_previous_success(self):
        good = self.take()
        self.assertTrue(good['ok'])
        def corrupt(name, limit):
            yield b'wrong bytes'
        with patch.object(self.bucket, '_read', side_effect=corrupt):
            bad = self.take(2)
        self.assertEqual(bad['error'], 'readback_mismatch')
        self.assertFalse(bad['ok'])
        self.assertEqual(bad['status'], 'local_only')
        self.assertEqual(good['lastRemoteSuccessAt'], bad['lastRemoteSuccessAt'])
        self.assertFalse(any(bad['backupId'] in key and key.endswith('manifest.json')
                             for key in self.bucket.objects))
        self.assertEqual(len(list(self.local.glob('*.sqlite3'))), 4)
        self.assertFalse(list(self.local.glob('.sbb-backup-*')))

    def test_disk_missing_catalog_and_invalid_db_preserve_last_set(self):
        self.assertTrue(self.take()['ok'])
        existing = {p: p.read_bytes() for p in self.local.glob('*.sqlite3')}
        self.assertEqual(self.take()['error'], 'timestamp_collision')
        with patch.object(backup.shutil, 'disk_usage', return_value=SimpleNamespace(
                free=2*1024**3 + 16384, total=10*1024**3)):
            self.assertEqual(self.take(2)['error'], 'insufficient_space')
        self.games.unlink()
        self.assertEqual(self.take(3)['error'], 'missing_catalog')
        self.assertFalse(self.games.exists())
        self.games.write_bytes(b'not a database' * 100)
        self.assertEqual(self.take(4)['status'], 'failed')
        self.assertEqual(existing, {p: p.read_bytes() for p in self.local.glob('*.sqlite3')})

    def test_local_retention_restricted_to_timestamped_copies(self):
        self.local.mkdir()
        protected = ['migration.sqlite3', 'history-xxxxxxxxTxxxxxxZ.sqlite3', 'history-20260101T000000Z.sqlite3.bak']
        for name in protected:
            (self.local / name).touch()
        for day in range(1, 6):
            result = self.take(day, remote=False)
            self.assertEqual(result['status'], 'local_only')
            self.assertFalse(result['remoteConfigured'])
        expected = {f'{f}-2026010{day}T000000Z.sqlite3' for f in backup.FAMILIES[:2] for day in range(3, 6)}
        self.assertEqual({p.name for p in self.local.iterdir()}, expected.union(protected, {'.backup.lock'}))

    def test_restore_rejects_corrupted_object_and_traversal(self):
        stamp = self.take()['backupId']
        dest = self.state / 'drill'
        prefix = f'sbb-backups/{stamp}/'
        self.bucket.objects[prefix + 'history.sqlite3'] = b'bad'
        with self.assertRaisesRegex(backup.Failure, 'readback_mismatch'):
            backup.restore(self.bucket, stamp, dest)
        self.assertFalse(dest.exists())
        doc = json.loads(self.bucket.objects[prefix + 'manifest.json'])
        doc['files']['../bad'] = doc['files']['history']
        self.bucket.objects[prefix + 'manifest.json'] = json.dumps(doc).encode()
        with self.assertRaisesRegex(backup.Failure, 'invalid_manifest'):
            backup.restore(self.bucket, stamp, dest)
        self.assertFalse(dest.exists())
        self.assertFalse((self.state / 'bad.sqlite3').exists())

    def test_restore_requires_complete_manifest(self):
        stamp = self.take()['backupId']
        manifest = f'sbb-backups/{stamp}/manifest.json'
        doc = json.loads(self.bucket.objects[manifest])
        del doc['files']['game-centers']
        self.bucket.objects[manifest] = json.dumps(doc).encode()
        with self.assertRaisesRegex(backup.Failure, 'invalid_manifest'):
            backup.restore(self.bucket, stamp, self.state / 'drill')
        self.assertFalse((self.state / 'drill').exists())

    def test_credential_and_provider_errors_are_redacted(self):
        with patch.object(self.bucket, 'put', side_effect=OSError('Bearer confidential')):
            result = self.take()
        self.assertNotIn('confidential', json.dumps(result))
        self.assertEqual(result['error'], 'OSError')
        self.assertFalse(result['ok'])

    def test_private_transport_upload_is_create_only_and_reads_are_bounded(self):
        bucket = backup.PrivateBucket('sbb-test')
        with patch.object(backup.http.client, 'HTTPSConnection') as connect, patch.object(bucket, '_headers', return_value={}):
            connection = connect.return_value
            response = connection.getresponse.return_value
            response.status = 200
            bucket.put('a/b', self.history)
            request = connection.request.call_args[0]
            self.assertEqual(request[0], 'POST')
            self.assertIn('ifGenerationMatch=0', request[1])
            self.assertIn('name=a%2Fb', request[1])
            response.read.return_value = b'123456'
            with self.assertRaisesRegex(backup.Failure, 'unexpected_size'):
                bucket.get('a/b', self.state / 'oversized', 5)
            self.assertIn('/o/a%2Fb?alt=media', connection.request.call_args[0][1])


if __name__ == '__main__':
    unittest.main()
