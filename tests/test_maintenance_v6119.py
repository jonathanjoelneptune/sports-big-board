"""No-restart update is possible only for healthy, identical deployed code."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'cloud/vm'))
from maintenance_match import matches


class MatchTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.old, self.new, self.work = root/'old', root/'new', root/'status'
        self.work.mkdir()
        for name in ('main', 'audit'):
            (self.work / (name+'.json')).write_text(json.dumps(
                dict(ok=True, version='6.1.19', canonical=True, browserOwned=False)))
        for d in (self.new, self.old):
            (d/'cloud/vm').mkdir(parents=True)
            (d/'VERSION').write_text('6.1.19')
            (d/'server.py').write_text('code')
            (d/'media_audit_service.py').write_text('audit')

    def test_backup_only_is_eligible(self):
        (self.new/'cloud/vm/backup_state.py').write_text('new')
        self.assertTrue(matches(self.old, self.new, self.work))

    def test_changed_code_requires_normal_deploy(self):
        (self.new/'server.py').write_text('changed')
        self.assertFalse(matches(self.old, self.new, self.work))
        (self.new/'server.py').write_text('code')
        (self.old/'media_audit_service.py').unlink()
        self.assertFalse(matches(self.old, self.new, self.work))

    def test_bad_status_or_different_release_requires_normal_deploy(self):
        for name in ('main', 'audit'):
            path = self.work/(name+'.json')
            previous = path.read_text()
            for row in ({'ok': False, 'version': '6.1.19'}, {'ok': True, 'version': 'old'}):
                path.write_text(json.dumps(row))
                self.assertFalse(matches(self.old, self.new, self.work))
            path.write_text(previous)


if __name__ == '__main__':
    unittest.main()
