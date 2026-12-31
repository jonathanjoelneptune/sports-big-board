import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from test_backup_v6119 import MemoryBucket, backup, database

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'cloud' / 'gcp'))
import publish_recent_backup as publish


class RecentBackup(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name).resolve()
        (self.root / 'cache').mkdir()
        for name in backup.FAMILIES:
            folder = self.root if name.endswith('-v6') else self.root / 'cache'
            database(folder / (name + '.sqlite3'))
        self.local = backup.backup(self.root, '')
        self.assertEqual(self.local['status'], 'local_only')
        self.bucket = MemoryBucket()
        self.api = dict(vars(backup), PrivateBucket=lambda name: self.bucket)
        self.meta = dict(copy.deepcopy(publish.SPEC), projectNumber='123')

    def test_private_create_and_verify(self):
        req = Mock(side_effect=[None, self.meta, self.meta])
        publish.destination(None, '123', req)
        self.assertEqual(req.call_count, 3)
        self.assertEqual(req.call_args_list[1].kwargs, dict(create=True))

    def test_reject_foreign_or_unsafe_destination(self):
        for bad in [dict(projectNumber=2), dict(iamConfiguration={}), dict(lifecycle={}),
                    dict(softDeletePolicy={'retentionDurationSeconds': '604800'}), dict(location='EU')]:
            req = Mock(return_value=dict(self.meta, **bad))
            with self.assertRaises(SystemExit):
                publish.destination(None, '123', req)
            req.assert_called_once_with(None)

    @patch.object(publish, 'project_number', return_value='123')
    def test_existing_copy_and_restore(self, _):
        publish.publish_existing(self.api, self.root, Mock())
        health = json.loads((self.root / 'backup-health.json').read_bytes())
        self.assertTrue(health['remoteVerified'])
        self.assertEqual(health['lastSuccessAt'], self.local['lastSuccessAt'])
        backup.restore(self.bucket, self.local['backupId'], self.root / 'drill')
        self.assertEqual(len(list((self.root / 'drill').glob('*.sqlite3'))), 3)
        self.assertEqual(len(list((self.root / 'backups').glob('*.sqlite3'))), 3)

    @patch.object(publish, 'project_number', return_value='123')
    def test_no_success_on_failed_upload(self, _):
        self.bucket.put = Mock(side_effect=backup.Failure('upload_http_403'))
        with self.assertRaises(backup.Failure):
            publish.publish_existing(self.api, self.root, Mock())
        self.assertEqual(json.loads((self.root / 'backup-health.json').read_bytes()), self.local)

    def test_refuses_modified_set(self):
        next((self.root / 'backups').glob('*.sqlite3')).write_bytes(b'bad')
        with self.assertRaises(SystemExit):
            publish.publish_existing(self.api, self.root, Mock())
        self.assertFalse(self.bucket.objects)


if __name__ == '__main__':
    unittest.main()
