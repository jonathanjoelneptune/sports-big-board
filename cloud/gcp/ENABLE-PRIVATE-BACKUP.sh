#!/usr/bin/env bash
# Optional operator step AFTER deploying v6.1.19.
# For authorized deployment automation split --enable into two steps:
#   --provision-only from CI with existing cloud credentials, no SSH
#   --install-on-vm as root on the deployed VM with the same project and bucket
# SBB_PROJECT_ID=your-project bash cloud/gcp/ENABLE-PRIVATE-BACKUP.sh --enable
set -euo pipefail
if [[ $# != 1 || ! "$1" =~ ^--(enable|provision-only|install-on-vm)$ ]]; then
  echo "Set SBB_PROJECT_ID and pass --enable to authorize billable regional Cloud Storage and daily backups." >&2
  exit 2
fi
mode="$1"
project="${SBB_PROJECT_ID:?Set SBB_PROJECT_ID to the VM project ID}"
zone="${SBB_ZONE:-us-west2-b}"
vm="${SBB_VM_NAME:-sports-big-board}"
bucket="${SBB_BACKUP_BUCKET:-$project-sbb-backups}"
region="${zone%-*}"
if ! [[ "$bucket" =~ ^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$ && "$vm" =~ ^[a-z][a-z0-9-]*$ &&
        "$zone" =~ ^[a-z0-9-]+-[a-z]$ && "$project" =~ ^[a-z][a-z0-9-]*$ ]]; then
  echo "Invalid project, zone, VM or bucket name. Use a bare bucket name with letters, digits and dashes." >&2
  exit 2
fi
# Check the installed backup job before creating any paid resources. All values
# interpolated into the SSH command have been restricted to safe characters.
run_vm() {
  if [[ "$mode" == --install-on-vm ]]; then
    bash -seu -- "$bucket" "$1"
    return
  fi
  gcloud compute ssh "${target[@]}" --ssh-key-expire-after=60m --command="sudo -n bash -seu -- $bucket $1"
}
vm_setup() {
  run_vm "$1" <<'REMOTE'
bucket="$1"
unit=sports-big-board-backup
dir="/etc/systemd/system/$unit.service.d"
file="$dir/60-private-backup.conf"
entry="$(printf '[Service]\nEnvironment=SBB_BACKUP_BUCKET=%s' "$bucket")"
mountpoint -q /var/lib/sports-big-board || { echo "State disk is not mounted." >&2; exit 1; }
systemctl is-enabled --quiet "$unit.timer"
systemctl is-active --quiet "$unit.timer"
grep -q SBB_BACKUP_BUCKET /opt/sports-big-board/current/cloud/vm/backup_state.py ||
  { echo "Deploy v6.1.19 before enabling private backups." >&2; exit 1; }
if grep -Eq '^[[:space:]]*SBB_BACKUP_BUCKET=' /etc/sports-big-board/sbb.env ||
   [[ -L "$file" || ( -f "$file" && "$(cat "$file")" != "$entry" ) ]]; then
  echo "Conflicting backup configuration. Resolve it before enabling this bucket." >&2
  exit 1
fi
[[ "$2" == apply ]] || exit 0
install -d -m 0755 "$dir"
printf '%s\n' "$entry" > "$file"
systemctl daemon-reload
started="$(date +%s)"
systemctl start "$unit.service"
# The service verifies each downloaded DB and the published manifest.
python3 - "$started" <<'PY'
import json, sys
h = json.load(open('/var/lib/sports-big-board/backup-health.json'))
if not (h.get('ok') and h.get('remoteVerified') and h.get('status') == 'verified'
        and h.get('lastRemoteSuccessAt', 0) >= int(sys.argv[1])):
    sys.exit('No fresh verified backup was recorded.')
print('Verified backup', h['backupId'], h['bytes'], 'bytes')
PY
REMOTE
}

if [[ "$mode" == --install-on-vm ]]; then
  [[ "$EUID" == 0 ]] || { echo "Run --install-on-vm as root." >&2; exit 1; }
  vm_setup apply
  exit 0
fi
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
target=("$vm" "--zone=$zone" "--project=$project")
echo "Checking $project/$zone/$vm for daily backups to gs://$bucket (14-day lifecycle, soft delete off)."
gcloud compute instances describe "${target[@]}" --format='json(status,serviceAccounts)' > "$tmp/vm.json"
account="$(python3 - "$tmp/vm.json" <<'PY'
import json, sys
vm = json.load(open(sys.argv[1]))
accounts = vm.get('serviceAccounts') or []
if vm.get('status') != 'RUNNING' or len(accounts) != 1 or not accounts[0].get('email'):
    sys.exit('A running VM with an attached service account is required. No changes made.')
allowed = {'https://www.googleapis.com/auth/' + s for s in
           ('cloud-platform', 'devstorage.read_write', 'devstorage.full_control')}
if not allowed.intersection(accounts[0].get('scopes') or []):
    sys.exit('VM OAuth scopes cannot write to Storage. No changes made. Schedule a maintenance window '
             'to add https://www.googleapis.com/auth/devstorage.read_write, preserving other required '
             'scopes and the service account. Review its existing IAM permissions before expanding scopes. '
             'Rerun after the VM is back online.')
print(accounts[0]['email'])
PY
)"
if [[ "$mode" == --enable ]]; then vm_setup check; fi

cat > "$tmp/lifecycle.json" <<'JSON'
{"rule":[{"action":{"type":"Delete"},"condition":{"age":14,"matchesPrefix":["sbb-backups/"]}}]}
JSON
url="gs://$bucket"
number="$(gcloud projects describe "$project" --format='value(projectNumber)')"
[[ "$number" =~ ^[0-9]+$ ]] || exit 1
describe_bucket() {
  gcloud storage buckets describe "$url" --project="$project" --raw --format=json > "$tmp/bucket.json"
}
if ! describe_bucket 2>"$tmp/describe.err"; then
  if ! grep -Eq '404|[Nn]ot [Ff]ound|does not exist' "$tmp/describe.err"; then
    cat "$tmp/describe.err" >&2
    exit 1
  fi
  gcloud storage buckets create "$url" --project="$project" --location="$region" \
    --default-storage-class=STANDARD --uniform-bucket-level-access --public-access-prevention \
    --lifecycle-file="$tmp/lifecycle.json" --soft-delete-duration=0 --labels=sbb-purpose=private-backup
  describe_bucket
fi
# A retry may reuse our own dedicated bucket. Never adopt a foreign or general
# purpose bucket, change an existing lifecycle, or grant project-level roles.
python3 - "$tmp/bucket.json" "$number" "$region" "$tmp/lifecycle.json" <<'PY'
import json, sys
meta = json.load(open(sys.argv[1]))
iam = meta.get('iamConfiguration', {})
if not (str(meta.get('projectNumber')) == sys.argv[2] and meta.get('location', '').lower() == sys.argv[3]
        and meta.get('labels', {}).get('sbb-purpose') == 'private-backup'
        and iam.get('publicAccessPrevention') == 'enforced'
        and iam.get('uniformBucketLevelAccess', {}).get('enabled') is True
        and meta.get('storageClass') == 'STANDARD'
        and not meta.get('versioning', {}).get('enabled')
        and not int(meta.get('softDeletePolicy', {}).get('retentionDurationSeconds', 0))
        and meta.get('lifecycle') == json.load(open(sys.argv[4]))):
    sys.exit('Bucket ownership or settings differ. Choose a new, dedicated SBB_BACKUP_BUCKET.')
PY
for role in roles/storage.objectCreator roles/storage.objectViewer; do
  gcloud storage buckets add-iam-policy-binding "$url" --project="$project" \
    --member="serviceAccount:$account" --role="$role" >/dev/null
done
if [[ "$mode" == --provision-only ]]; then
  echo "Provisioned $url. Run --install-on-vm using this project and bucket to activate and verify."
  exit 0
fi
if ! vm_setup apply; then
  echo "Backup verification failed. Bucket and grants remain. Check sudo journalctl -u sports-big-board-backup.service and retry after IAM propagation." >&2
  exit 1
fi
echo "Verified daily backups to $url/sbb-backups/."
