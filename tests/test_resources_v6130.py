"""Test the shared valve for background work and the private Chrome work directory."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import sbb_browser_space as space
import sbb_load as load


@unittest.skipUnless(os.name=='posix','VM safeguards')
class Resources(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.enterContext(patch.dict(os.environ, SBB_ACTIVITY_DIR=str(self.state)))
        self.enterContext(patch.object(load, 'FALLBACK', self.state/'guard-fallback.json'))

    def check(self):
        load._cached.clear()
        return load.pressure(self.state)

    def test_guard_precedence_and_expiration(self):
        self.assertEqual('', self.check())
        load.note_viewer(self.state)
        self.assertEqual('media-playback', self.check())
        marker = self.state / '.sbb-viewer'
        self.assertEqual(marker.stat().st_size, 0)
        with patch.object(os, 'utime') as stamp:
            load.note_viewer(self.state)
            stamp.assert_not_called()
        guard = self.state / 'health-guard.json'
        now = int(time.time())
        guard.write_text(json.dumps(dict(checkedAt=now-1, resourcePressure=True)))
        self.assertEqual('resource-pressure', self.check())
        load.FALLBACK.write_text(json.dumps(dict(checkedAt=now,storagePressure=True)))
        self.assertEqual('storage-pressure', self.check())
        os.utime(marker,(now-60,now-60))
        with patch.object(load.time,'time',return_value=now+181):
            self.assertEqual('', self.check())
            (self.state/'.sbb-storage-pressure').touch()
            self.assertEqual('storage-pressure', self.check())

    def test_marker_and_status_ignore_symlinks(self):
        original=self.state/'another'
        original.write_bytes(b'confidential')
        generation=original.stat().st_mtime_ns
        (self.state/'.sbb-viewer').symlink_to(original)
        (self.state/'health-guard.json').symlink_to(original)
        load.note_viewer(self.state)
        self.assertEqual('', self.check())
        self.assertEqual(generation,original.stat().st_mtime_ns)
        self.assertEqual(original.read_bytes(),b'confidential')

    def test_workspace_does_not_spill(self):
        cache=self.state/'unmounted'
        cache.mkdir()
        with self.assertRaises(OSError):
            space.prepare(cache,self.state)
        self.assertFalse((cache/'work').exists())
        link=self.state/'link'
        link.symlink_to(cache)
        with self.assertRaises(OSError):
            space.prepare(link,self.state)

    def test_reap_only_abandoned_owned_profiles(self):
        dead='sbb-probe-99000000-abcdefgh'
        paths=[self.state/d for d in (dead,'sbb-probe-99000001-abcdefgh',f'sbb-probe-{os.getpid()}-abcdefgh',
                                       'other','sbb-probe-99000002-abcdefgh')]
        for ix,folder in enumerate(paths):
            folder.mkdir()
            if ix==1:continue
            marker=folder/space.MARKER
            marker.touch()
            if ix!=4:os.utime(marker,(1,1))
        (self.state/'sbb-probe-99000003-abcdefgh').symlink_to(paths[3])
        space.reap(self.state)
        self.assertFalse(paths[0].exists())
        self.assertTrue(all(p.exists() for p in paths[1:]))

    def test_probe_disk_limits(self):
        options=SimpleNamespace(add_argument=lambda arg: flags.append(arg))
        flags=[]
        with patch.dict(os.environ,SBB_AUDIT_CACHE_ROOT=''):
            driver,tmp=space.launch(SimpleNamespace(Chrome=lambda **kw:'test'),options,self.state)
        self.assertEqual(driver,'test')
        self.assertIsNone(tmp)
        self.assertIn('--disk-cache-size=67108864',flags)
        self.assertIn('--media-cache-size=33554432',flags)

if __name__=='__main__':
    unittest.main()
