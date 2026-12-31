"""Run the operator script against a local gcloud double only."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'cloud' / 'gcp' / 'ENABLE-PRIVATE-BACKUP.sh'

FAKE = r'''#!/usr/bin/env bash
set -euo pipefail
echo "$*" >> calls
case "$*" in
  "compute instances describe "*)
    printf '{"status":"RUNNING","serviceAccounts":[{"email":"sbb@example.invalid","scopes":["https://www.googleapis.com/auth/%s"]}]}\n' "$SCOPE" ;;
  "compute ssh "*)
    cat > vm.sh
    bash -n vm.sh
    if [[ "$*" == *" apply" && "$MODE" == "invalid_health" ]]; then exit 1; fi ;;
  "projects describe "*) echo 123 ;;
  "storage buckets describe "*)
    if [[ "$MODE" == forbidden ]]; then echo '403 Forbidden' >&2; exit 1; fi
    if [[ "$MODE" == new && ! -e lifecycle.json ]]; then echo '404 Not Found' >&2; exit 1; fi
    cat bucket.json ;;
  "storage buckets create "*)
    for arg in "$@"; do
      if [[ "$arg" == --lifecycle-file=* ]]; then cp "${arg#*=}" lifecycle.json; fi
    done ;;
  "storage buckets add-iam-policy-binding "*) ;;
  *) echo "Unexpected command" >&2; exit 2 ;;
esac
'''

class SetupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        fake = self.directory / 'gcloud'
        fake.write_text(FAKE)
        fake.chmod(0o700)
        self.policy = {'rule': [{'action': {'type': 'Delete'},
                                'condition': {'age': 14, 'matchesPrefix': ['sbb-backups/']}}]}
        self.meta = {'projectNumber': '123', 'location': 'US-WEST2', 'storageClass': 'STANDARD',
                     'labels': {'sbb-purpose': 'private-backup'}, 'lifecycle': self.policy,
                     'iamConfiguration': {'publicAccessPrevention': 'enforced',
                                          'uniformBucketLevelAccess': {'enabled': True}}}

    def invoke(self, mode='new', scope='devstorage.read_write', enabled=True, bucket='', action='--enable'):
        (self.directory / 'bucket.json').write_text(json.dumps(self.meta))
        result = subprocess.run(['bash', str(SCRIPT)] + ([action] if enabled else []),
                                cwd=self.directory, text=True, capture_output=True,
                                env={'PATH': str(self.directory) + os.pathsep + os.environ['PATH'],
                                     'SBB_PROJECT_ID': 'test-project', 'MODE': mode,
                                     'SBB_BACKUP_BUCKET': bucket, 'SCOPE': scope})
        log = self.directory / 'calls'
        self.calls = log.read_text() if log.exists() else ''
        return result

    def test_requires_explicit_enable_and_valid_bucket(self):
        self.assertNotEqual(self.invoke(enabled=False).returncode, 0)
        self.assertNotEqual(self.invoke(bucket='x; echo unsafe').returncode, 0)
        self.assertFalse(self.calls)

    def test_scope_gate_precedes_ssh_storage_and_iam(self):
        result = self.invoke(scope='devstorage.read_only')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('maintenance window', result.stderr)
        self.assertEqual(len(self.calls.splitlines()), 1)

    def test_private_bucket_and_vm_setup(self):
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads((self.directory / 'lifecycle.json').read_text()), self.policy)
        self.assertIn('create gs://test-project-sbb-backups', self.calls)
        for option in ('--public-access-prevention', '--uniform-bucket-level-access', '--location=us-west2',
                       '--soft-delete-duration=0', '--default-storage-class=STANDARD',
                       'roles/storage.objectCreator', 'roles/storage.objectViewer'):
            self.assertIn(option, self.calls)
        self.assertEqual(self.calls.count('--member=serviceAccount:sbb@example.invalid'), 2)
        self.assertNotIn('projects add-iam', self.calls)
        self.assertEqual(self.calls.count('compute instances'), 1)
        remote = (self.directory / 'vm.sh').read_text()
        for token in ('60-private-backup.conf', 'Environment=SBB_BACKUP_BUCKET=', 'lastRemoteSuccessAt',
                      "h.get('remoteVerified')", 'systemctl start "$unit.service"'):
            self.assertIn(token, remote)
        self.assertTrue(self.calls.rstrip().endswith(' apply'))

    def test_provision_only_never_connects_to_vm(self):
        result = self.invoke(action='--provision-only')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('compute ssh', self.calls)
        self.assertEqual(self.calls.count('add-iam'), 2)
        self.assertIn('Run --install-on-vm', result.stdout)

    def test_refuses_foreign_bucket(self):
        self.meta['projectNumber'] = 456
        self.assertNotEqual(self.invoke(mode='existing').returncode, 0)
        self.assertNotIn('add-iam', self.calls)
        self.assertNotIn(' apply', self.calls)

    def test_does_not_create_on_access_denied(self):
        self.assertNotEqual(self.invoke(mode='forbidden').returncode, 0)
        self.assertNotIn('buckets create', self.calls)
        self.assertNotIn('add-iam', self.calls)

    def test_safe_retry_reuses_bucket_and_reports_unverified_attempt(self):
        result = self.invoke(mode='invalid_health', scope='cloud-platform')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('verification failed', result.stderr)
        self.assertNotIn('buckets create', self.calls)


if __name__ == '__main__':
    unittest.main()
