#!/usr/bin/env bash
# Approved maintenance window. Run only after the deployed API and worker are both ready.
set -euo pipefail
[[ "${1-}" == --apply && "$#" == 1 ]] || { echo 'Use --apply to authorize the Storage scope change.' >&2; exit 2; }
here="$(cd "$(dirname "$0")" && pwd)"
export SBB_PROJECT_ID=sportsbigboard SBB_ZONE=us-west2-b SBB_VM_NAME=sports-big-board
export SBB_BACKUP_BUCKET=sportsbigboard-sbb-backups
td="$(mktemp -d)"
trap 'rm -rf "$td"' EXIT
remote() {
    gcloud compute ssh sports-big-board --project=sportsbigboard --zone=us-west2-b \
      --quiet --ssh-key-file="$td/key" --ssh-key-expire-after=60m --command="$1"
}
# Deploy just the guard script before the restart. No change to app code or state.
remote 'set -eu; sudo -n tee /usr/local/libexec/sbb-health-guard.next >/dev/null; sudo -n chmod 0755 /usr/local/libexec/sbb-health-guard.next; sudo -n mv /usr/local/libexec/sbb-health-guard.next /usr/local/libexec/sbb-health-guard.py' < "$here/../vm/health_guard.py"
# A running local copy can be several GB. Do not interrupt it, even for maintenance.
remote 'sudo -n bash -s' <<'GUEST'
set -euo pipefail
[[ "$(cat /opt/sports-big-board/current/VERSION)" == 6.1.19 ]]
mountpoint -q /var/lib/sports-big-board
mountpoint -q /var/lib/sbb-media-cache
[[ ! -e /run/sbb-deploying ]]
systemctl is-active --quiet sports-big-board-health-guard.timer
for _ in {1..180}; do
  state="$(systemctl show sports-big-board-backup -p ActiveState --value)"
  if [[ "$state" == inactive || "$state" == failed ]]; then break; fi
  sleep 15
done
[[ "$state" == inactive || "$state" == failed ]]
[[ ! -e /run/sbb-deploying ]]
curl -fsS --max-time 25 --retry 2 --retry-all-errors http://127.0.0.1:8080/api/status >/dev/null
curl -fsS --max-time 25 --retry 2 --retry-all-errors http://127.0.0.1:8091/status >/dev/null
GUEST
python3 "$here/backup_scope.py" --apply
for _ in {1..120}; do
    if curl --max-time 8 --silent --fail https://34-20-148-56.sslip.io/api/status > "$td/main" &&
       curl --max-time 8 --silent --fail https://34-20-148-56.sslip.io/api/media-audit/status > "$td/audit" &&
       python3 - "$td" <<'PY'
from pathlib import Path
import sys, json
for name in ['main', 'audit']:
    row = json.loads((Path(sys.argv[1])/name).read_text())
    if not row.get('ok') or row.get('version') != '6.1.19':
        sys.exit(1)
PY
    then
        echo 'Both public services passed after maintenance.'
        if ! bash "$here/ENABLE-PRIVATE-BACKUP.sh" --enable > "$td/enable.log" 2>&1; then
            if grep -Eqi 'forbidden|403|denied|does not have|permission' "$td/enable.log"; then
                echo 'Cloud Storage provisioning needs an operator with bucket permissions.'
                grep -Eo 'storage[.]buckets[.][[:alnum:]]+|resourcemanager[.]projects[.][[:alnum:]]+' "$td/enable.log" | sort -u || true
            else
                echo 'Backup setup or verification failed. Recheck the service and bucket before retrying.'
                grep -E 'Bucket ownership|Verification failed|No fresh verified|Storage write scope|Verify VM|Conflicting backup|retry after IAM' "$td/enable.log" || true
            fi
            exit 1
        fi
        echo 'Cloud Storage copy uploaded, downloaded and verified.'
        exit 0
    fi
    sleep 8
done
echo 'Public status did not recover in time. Check the VM before another attempt.' >&2
exit 1
