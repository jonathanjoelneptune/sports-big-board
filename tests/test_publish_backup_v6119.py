import io
import json
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'cloud/gcp'))
import publish_backup as pub

STAMP = '20261231T190000Z'
NAMES = pub.NAMES + ['manifest.json']
URLS = {verb:{name:f'https://storage.googleapis.com/{pub.BUCKET}/sbb-backups/{STAMP}/{name}?X-Goog-Signature=redacted' for name in NAMES} for verb in ('PUT','GET')}


class Upload(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.report = self.root/'backup-health.json'
        self.report.write_text(json.dumps(dict(status='local_only', backupId=STAMP, bytes=3072, lastSuccessAt=int(time.time()))))
        backups = self.root/'backups'
        backups.mkdir()
        for name in pub.NAMES:
            (backups/f'{name[:-8]}-{STAMP}.sqlite3').write_bytes(b'z'*1024)

    def test_complete_and_failed_sets(self):
        with patch.object(pub,'upload_and_compare',side_effect=ValueError):
            with self.assertRaises(ValueError):
                pub.send(self.root,STAMP,URLS)
            self.assertEqual(pub.latest(self.root)['status'],'local_only')
        with patch.object(pub,'upload_and_compare',return_value=dict(bytes=1024,sha256='test')) as call:
            pub.send(self.root,STAMP,URLS)
            self.assertEqual(call.call_count,4)
            self.assertEqual(call.call_args.args[1],'manifest.json')
            self.assertTrue(pub.latest(self.root)['remoteVerified'])

    def test_stale_or_wrong_stamp(self):
        with self.assertRaises(ValueError):
            pub.send(self.root,'20261230T190000Z',URLS)
        with patch.object(pub.time,'time',return_value=time.time()+38*3600):
            with self.assertRaises(ValueError):
                pub.latest(self.root)

    def test_fail_closed_transport(self):
        for host in ('other.invalid','storage.googleapis.com.example.com'):
            with self.assertRaises(ValueError):
                pub.url_path(URLS['GET'][NAMES[0]].replace('storage.googleapis.com',host),NAMES[0],STAMP)
        with patch.object(pub.http.client,'HTTPSConnection') as connection:
            client = connection.return_value
            client.getresponse.side_effect = [SimpleNamespace(status=200),SimpleNamespace(status=200,read=io.BytesIO(b'bad').read)]
            with self.assertRaises(ValueError):
                pub.upload_and_compare(URLS,NAMES[0],STAMP,self.report)
            self.assertEqual(client.request.call_args_list[0].kwargs['headers']['x-goog-if-generation-match'],'0')

    def test_signing_and_transport_keep_urls_out_of_arguments(self):
        def fixture(args, **kwargs):
            self.assertNotIn('redacted',str(args))
            if 'sign-url' in args:
                return SimpleNamespace(stdout=json.dumps([{'signed_url':s} for s in URLS['GET'].values()]),returncode=0)
            code=kwargs['input']
            compile(code,'guest','exec')
            if 'send' in args[-1]:
                self.assertIn('redacted',code)
                return SimpleNamespace(stdout='verified',returncode=0)
            return SimpleNamespace(stdout=STAMP,returncode=0)
        with patch.object(pub.subprocess,'run',side_effect=fixture):
            pub.run()


if __name__ == '__main__':
    unittest.main()
