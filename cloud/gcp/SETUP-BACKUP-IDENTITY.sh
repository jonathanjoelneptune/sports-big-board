#!/usr/bin/env bash
# One-time Cloud Shell setup: bash cloud/gcp/SETUP-BACKUP-IDENTITY.sh --enable
# After a partial run, use --resume ID with the unique ID printed on creation.
set -euo pipefail
project=sportsbigboard
url=gs://sportsbigboard-sbb-backups
account=sbb-private-backup@sportsbigboard.iam.gserviceaccount.com
deployer=sports-big-board-github@sportsbigboard.iam.gserviceaccount.com
description="Sports Big Board keyless backup writer for $url/sbb-backups/"
resume=""
if [[ $# == 2 && "$1" == --resume && "$2" =~ ^[0-9]{15,25}$ ]]; then
  resume="$2"
elif [[ $# != 1 || "$1" != --enable ]]; then
  echo 'Pass --enable to provision billable private backups in sportsbigboard.' >&2
  exit 2
fi
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
cloud() { gcloud "$@" --project="$project" --quiet; }
number="$(cloud projects describe "$project" --format='value(projectNumber)')"
[[ "$number" =~ ^[0-9]+$ ]] || exit 1
echo "Checking $project ($number), $url, and $account."
cloud iam service-accounts describe "$deployer" --format=json > "$tmp/deployer"
cloud projects get-iam-policy "$project" --format=json > "$tmp/policy"
python3 - "$tmp" "$deployer" "$account" <<'PY'
import json, sys
root, deployer, account = sys.argv[1:]
sa = json.load(open(root + '/deployer'))
if sa.get('email') != deployer or sa.get('projectId') != 'sportsbigboard' or sa.get('disabled'):
    sys.exit('Expected active GitHub deployment identity not found.')
for binding in json.load(open(root + '/policy')).get('bindings', []):
    if 'serviceAccount:' + account in binding['members']:
        sys.exit('Refusing to use a backup identity with direct project permissions.')
PY

cat > "$tmp/lifecycle.json" <<'JSON'
{"rule":[{"action":{"type":"Delete"},"condition":{"age":14,"matchesPrefix":["sbb-backups/"]}}]}
JSON
check_bucket() {
  cloud storage buckets describe "$url" --raw --format=json > "$tmp/bucket" || return 1
  python3 - "$tmp" "$number" <<'PY'
import json, sys
bucket = json.load(open(sys.argv[1] + '/bucket'))
iam = bucket.get('iamConfiguration', {})
if not (str(bucket.get('projectNumber')) == sys.argv[2] and bucket.get('location') == 'US-WEST2'
        and bucket.get('labels', {}).get('sbb-purpose') == 'private-backup'
        and iam.get('publicAccessPrevention') == 'enforced'
        and iam.get('uniformBucketLevelAccess', {}).get('enabled') is True
        and bucket.get('storageClass') == 'STANDARD' and not bucket.get('versioning', {}).get('enabled')
        and not int(bucket.get('softDeletePolicy', {}).get('retentionDurationSeconds', 0))
        and bucket.get('lifecycle') == json.load(open(sys.argv[1] + '/lifecycle.json'))):
    sys.exit('Refusing to adopt an unrelated or differently configured bucket.')
PY
}
new_bucket=0
if ! check_bucket 2>"$tmp/error"; then
  if ! grep -Eq '404|[Nn]ot [Ff]ound|does not exist' "$tmp/error"; then
    cat "$tmp/error" >&2
    exit 1
  fi
  new_bucket=1
fi
if [[ -z "$resume" ]]; then
  # Atomic creation must succeed. Never silently reuse a same-name identity.
  cloud iam service-accounts create sbb-private-backup --description="$description" \
    --display-name="Sports Big Board private backups"
fi
for delay in 0 2 4 8 16; do
  sleep "$delay"
  if cloud iam service-accounts describe "$account" --format=json > "$tmp/account"; then break; fi
done
python3 - "$tmp/account" "$account" "$description" "$resume" <<'PY'
import json, sys
sa = json.load(open(sys.argv[1]))
uid = sa.get('uniqueId', '')
if not (sa.get('projectId') == 'sportsbigboard' and sa.get('email') == sys.argv[2]
        and sa.get('description') == sys.argv[3] and not sa.get('disabled')
        and uid.isdigit() and (not sys.argv[4] or uid == sys.argv[4])):
    sys.exit('Unexpected backup identity. Stopping before granting any access.')
print('Record the backup identity ID for retries:', uid)
PY
keys="$(cloud iam service-accounts keys list --iam-account="$account" --managed-by=user --format='value(name)')"
[[ -z "$keys" ]] || { echo 'Refusing an identity with user-managed keys.' >&2; exit 1; }
cloud iam service-accounts get-iam-policy "$account" --format=json > "$tmp/grants"
python3 - "$tmp/grants" "$deployer" <<'PY'
import json, sys
for binding in json.load(open(sys.argv[1])).get('bindings', []):
    if binding != {'role': 'roles/iam.serviceAccountTokenCreator', 'members': ['serviceAccount:' + sys.argv[2]]}:
        sys.exit('Unexpected pre-existing permissions on backup identity.')
PY
if (( new_bucket )); then
  cloud storage buckets create "$url" --location=us-west2 --default-storage-class=STANDARD \
    --uniform-bucket-level-access --public-access-prevention --soft-delete-duration=0 \
    --lifecycle-file="$tmp/lifecycle.json" --labels=sbb-purpose=private-backup
  check_bucket
fi
for role in roles/storage.objectCreator roles/storage.objectViewer; do
  cloud storage buckets add-iam-policy-binding "$url" --member="serviceAccount:$account" --role="$role" >/dev/null
done
cloud iam service-accounts add-iam-policy-binding "$account" --member="serviceAccount:$deployer" \
  --role=roles/iam.serviceAccountTokenCreator --condition=None >/dev/null
echo "Private backup access configured. Run the backup workflow and check its verification result."
