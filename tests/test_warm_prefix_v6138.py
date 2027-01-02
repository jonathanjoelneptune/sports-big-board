"""No networking or real cache required."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import test_media_storage_v6119 as storage
from sbb.service_readiness import readiness


class Prefix(unittest.TestCase):
    setUpClass = classmethod(storage.MediaStorageChecks.setUpClass.__func__)
    patch = storage.MediaStorageChecks.patch
    def setUp(self):
        storage.MediaStorageChecks.setUp(self)
        self.s = storage.s
        self.patch(self.s, 'MEDIA_FILE_CACHE_HEAD_BYTES', 32)
        self.patch(self.s, '_media_foreground_busy', lambda:False)

    def reply(self, code=206, length=32):
        resp=storage.Reply(b'x'*length)
        resp.status=code
        resp.headers['Content-Range']='bytes 0-31/1000000'
        return resp

    def test_one_bounded_head_and_no_extra_work(self):
        s=self.s
        with patch.object(s,'urlopen',return_value=self.reply()) as open_url, patch.object(s,'_schedule_media_cache_full') as full:
            s._media_cache_prepare(storage.URL,prefix_only=True)
            self.assertEqual(open_url.call_args.args[0].get_header('Range'),'bytes=0-31')
            self.assertEqual(self.paths['head'].read_bytes(),b'x'*32)
            self.assertEqual(s._media_cache_meta(storage.URL)['preparedAt'],0)
            self.assertTrue(s.schedule_media_cache_prepare(storage.URL,priority_class='NEXT_PROGRAM'))
            full.assert_not_called()
            open_url.assert_called_once()

    def test_drop_if_busy_ignored_or_truncated(self):
        s=self.s
        for reply in (self.reply(200),self.reply(206,31)):
            with patch.object(s,'urlopen',return_value=reply):
                s._media_cache_prepare(storage.URL,prefix_only=True)
            self.assertFalse(self.paths['head'].exists())
        with patch.object(s,'_media_foreground_busy',return_value=True),patch.object(s,'urlopen') as open_url:
            self.assertFalse(s.schedule_media_cache_prepare(storage.URL,priority_class='NEXT_PROGRAM'))
            open_url.assert_not_called()


class Diagnostics(unittest.TestCase):
    def test_public_alerts_have_no_private_details(self):
        with tempfile.TemporaryDirectory() as folder:
            d=Path(folder)
            (d/'health-guard.json').write_text(json.dumps(dict(checkedAt=30,status='degraded',
               services={'main':{'ok':True}}, alerts=['/private','CACHE_RESERVE_WITHIN_7D',{},'MEMORY_LOW'])))
            info, code=readiness(d,now=32,fallback=d)
            self.assertEqual(code,200)
            self.assertEqual(info['reasons'],['CACHE_RESERVE_WITHIN_7D','MEMORY_LOW'])
            self.assertNotIn('private',str(info))
            self.assertEqual(readiness(d,now=300,fallback=d)[1],503)


if __name__=='__main__':
    unittest.main()
