"""Offline fixtures for the one-time VM storage scope change."""
import copy
import io
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'cloud/gcp'))
import backup_scope as scope
sys.path.pop(0)


class ScopeTests(unittest.TestCase):
    def setUp(self):
        self.identity = {'email': 'private@example.invalid', 'scopes': [scope.READ, 'logging', 'monitoring']}
        self.vm = dict(id='99', name=scope.VM, status='RUNNING', serviceAccounts=[self.identity],
                       networkInterfaces=[{'accessConfigs': [{'natIP': '192.0.2.1'}]}],
                       disks=[dict(source=name, boot=name == scope.VM, mode='READ_WRITE')
                              for name in (scope.VM, scope.DATA, scope.MEDIA)])
        self.ip = '192.0.2.1'
        self.bad_snapshot = self.denied = self.ignore = False
        self.actions = []
        m = patch.object(scope, 'api', side_effect=self.fake)
        m.start()
        self.addCleanup(m.stop)

    def fake(self, kind, action, name, *args):
        if kind == 'addresses':
            self.assertEqual(name, 'sports-big-board-ip')
            return dict(address=self.ip, status='IN_USE', addressType='EXTERNAL')
        if kind == 'disks':
            return dict(selfLink=name, id=name)
        if kind == 'snapshots':
            return dict(status='READY', sourceDiskId='oops' if self.bad_snapshot else name.split('-before-')[0])
        self.assertEqual((kind, name), ('instances', 'sports-big-board'))
        if action == 'describe':
            return copy.deepcopy(self.vm)
        self.actions.append(action)
        if action == 'stop':
            self.vm['status'] = 'TERMINATED'
        elif action == 'start':
            self.vm['status'] = 'RUNNING'
        elif action == 'set-service-account':
            self.assertEqual(self.vm['status'], 'TERMINATED')
            self.assertEqual(args[3], self.identity['email'])
            if self.denied:
                raise scope.Guard('denied')
            if not self.ignore:
                self.identity['scopes'] = args[5].split(',')
        else:
            self.fail('Unexpected API action')

    def test_exact_scope_and_no_repeated_restart(self):
        with redirect_stdout(io.StringIO()) as log:
            scope.run()
            self.assertFalse(self.actions)
            scope.run(True)
            scope.run(True)
        self.assertNotIn(self.identity['email'], log.getvalue())
        self.assertEqual(set(self.identity['scopes']), {scope.WRITE, 'logging', 'monitoring'})
        self.assertEqual(self.actions, ['stop', 'set-service-account', 'start'])

    def test_failed_change_still_starts(self):
        self.denied = True
        with self.assertRaises(scope.Guard):
            scope.run(True)
        self.assertEqual(self.vm['status'], 'RUNNING')
        self.assertEqual(self.actions, ['stop', 'set-service-account', 'start'])

    def test_post_start_verification(self):
        self.ignore = True
        with self.assertRaises(scope.Guard):
            scope.run(True)
        self.assertEqual(self.vm['status'], 'RUNNING')

    def test_preflight_blocks_unsafe_restart(self):
        self.ip = '192.0.2.2'
        with self.assertRaises(scope.Guard):
            scope.run(True)
        self.ip = '192.0.2.1'
        self.bad_snapshot = True
        with self.assertRaises(scope.Guard):
            scope.run(True)
        self.bad_snapshot = False
        self.vm['disks'].pop()
        with self.assertRaises(scope.Guard):
            scope.run(True)
        self.assertFalse(self.actions)


if __name__ == '__main__':
    unittest.main()
