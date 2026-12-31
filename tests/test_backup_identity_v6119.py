"""Exercise Cloud Shell bootstrap using a local gcloud double only."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'cloud/gcp/SETUP-BACKUP-IDENTITY.sh'
UID = '123456789123456789123'
FAKE = r'''#!/usr/bin/env bash
set -eu
echo "$*" >> calls
[[ "$*" == *"--project=sportsbigboard --quiet" ]] || exit 4
case "$*" in
  "projects describe "*) echo 123 ;;
  "projects get-iam-policy "*)
    if [[ "$MODE" == broad ]]; then
      echo '{"bindings":[{"role":"roles/editor","members":["serviceAccount:sbb-private-backup@sportsbigboard.iam.gserviceaccount.com"]}]}'
    else echo '{}'; fi ;;
  "iam service-accounts describe sports-big-board-github@"*)
    echo '{"email":"sports-big-board-github@sportsbigboard.iam.gserviceaccount.com","projectId":"sportsbigboard"}' ;;
  "storage buckets describe "*)
    if [[ "$MODE" == new && ! -f created ]]; then echo '404 Not Found' >&2; exit 1; fi
    if [[ "$MODE" == foreign ]]; then echo '{}'; exit; fi
    echo '{"projectNumber":"123","labels":{"sbb-purpose":"private-backup"},"location":"US-WEST2","storageClass":"STANDARD","iamConfiguration":{"uniformBucketLevelAccess":{"enabled":true},"publicAccessPrevention":"enforced"},"lifecycle":{"rule":[{"action":{"type":"Delete"},"condition":{"age":14,"matchesPrefix":["sbb-backups/"]}}]}}' ;;
  "iam service-accounts create sbb-private-backup "*)
    if [[ "$MODE" != new ]]; then exit 1; fi ;;
  "iam service-accounts describe sbb-private-backup@"*)
    echo '{"email":"sbb-private-backup@sportsbigboard.iam.gserviceaccount.com","uniqueId":"123456789123456789123","projectId":"sportsbigboard","description":"Sports Big Board keyless backup writer for gs://sportsbigboard-sbb-backups/sbb-backups/"}' ;;
  "iam service-accounts keys list "*) if [[ "$MODE" == key ]]; then echo user-managed; fi ;;
  "iam service-accounts get-iam-policy "*)
    if [[ "$MODE" == outsider ]]; then echo '{"bindings":[{"role":"roles/owner","members":["allUsers"]}]}'; else echo '{}'; fi ;;
  "storage buckets create "*) touch created ;;
  "storage buckets add-iam-policy-binding "*|"iam service-accounts add-iam-policy-binding "*) ;;
  *) exit 5 ;;
esac
'''

class IdentityTests(unittest.TestCase):
    def invoke(self, mode, *args):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            fake = folder / 'gcloud'
            fake.write_text(FAKE)
            fake.chmod(0o700)
            result = subprocess.run(['bash', str(SCRIPT), *args], cwd=folder, text=True,
                                    capture_output=True, env={'PATH': tmp + ':' + os.environ['PATH'], 'MODE': mode})
            log = folder / 'calls'
            self.calls = log.read_text() if log.exists() else ''
            return result

    def test_grants_only_expected_bindings(self):
        result = self.invoke('new', '--enable')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls.count('add-iam-policy-binding'), 3)
        self.assertNotIn('compute ', self.calls)
        self.assertNotIn('keys create', self.calls)
        self.assertNotIn('projects add-iam', self.calls)
        for token in ('--uniform-bucket-level-access', '--public-access-prevention', '--soft-delete-duration=0',
                      '--location=us-west2', '--lifecycle-file=', 'roles/storage.objectCreator',
                      'roles/storage.objectViewer', 'roles/iam.serviceAccountTokenCreator',
                      'iam service-accounts add-iam-policy-binding sbb-private-backup@sportsbigboard.iam.gserviceaccount.com',
                      '--member=serviceAccount:sports-big-board-github@sportsbigboard.iam.gserviceaccount.com'):
            self.assertIn(token, self.calls)

    def test_refuses_other_identities_and_unexpected_access(self):
        for mode, args in [('existing', ['--enable']), ('existing', ['--resume', UID[:-1]+'9']),
                           ('new', []), *[(m, ['--resume', UID]) for m in ('broad', 'key', 'outsider', 'foreign')]]:
            with self.subTest(mode=mode, args=args):
                self.assertNotEqual(self.invoke(mode, *args).returncode, 0)
                self.assertNotIn('add-iam-policy-binding', self.calls)

    def test_explicit_verified_retry(self):
        result = self.invoke('existing', '--resume', UID)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(' create ', self.calls)


if __name__ == '__main__':
    unittest.main()
