#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
VERSION="$(tr -d '[:space:]' < "$ROOT/VERSION")"
PROJECT_ID="${SBB_PROJECT_ID:-}"
ZONE="${SBB_ZONE:-us-west2-b}"
VM_NAME="${SBB_VM_NAME:-sports-big-board}"
COMMIT_SHA="${GITHUB_SHA:-manual}"
SHORT_SHA="${COMMIT_SHA:0:12}"
if [[ -z "$VERSION" ]]; then echo "VERSION file is empty."; exit 1; fi
if [[ -z "$PROJECT_ID" ]]; then echo "SBB_PROJECT_ID is required."; exit 1; fi
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
ARCHIVE="$TMP/sbb-release.tgz"
tar --exclude='.git' --exclude='.pages-dist' --exclude='gha-creds-*.json' \
  --exclude='*.sqlite3' --exclude='*.sqlite3-wal' --exclude='*.sqlite3-shm' \
  -czf "$ARCHIVE" -C "$ROOT" .
REMOTE_ARCHIVE="/tmp/sbb-release-${SHORT_SHA}.tgz"
echo "Deploying Sports Big Board v${VERSION} (${SHORT_SHA}) to ${VM_NAME} in ${ZONE}..."

# GitHub-hosted runners need a temporary SSH key installed on the VM. Keep
# Use one short-lived key. An authentication problem must never reset a host.
SSH_KEY_EXPIRE_AFTER="${SBB_SSH_KEY_EXPIRE_AFTER:-60m}"
SSH_READY_ATTEMPTS="${SBB_SSH_READY_ATTEMPTS:-2}"
SSH_READY_TIMEOUT_SECONDS="${SBB_SSH_READY_TIMEOUT_SECONDS:-60}"
SSH_READY_SLEEP_SECONDS="${SBB_SSH_READY_SLEEP_SECONDS:-10}"
SSH_CONNECT_TIMEOUT_SECONDS="${SBB_SSH_CONNECT_TIMEOUT_SECONDS:-20}"
SSH_UPLOAD_TIMEOUT_SECONDS="${SBB_SSH_UPLOAD_TIMEOUT_SECONDS:-180}"
SSH_REMOTE_TIMEOUT_SECONDS="${SBB_SSH_REMOTE_TIMEOUT_SECONDS:-3600}"
SSH_KEY_PATH="$TMP/google_compute_engine"
KNOWN_HOSTS="$TMP/known_hosts"
SSH_READY=0
SSH_USER=""
VM_IP=""

mkdir -p "$(dirname "$SSH_KEY_PATH")"
touch "$KNOWN_HOSTS"
chmod 600 "$KNOWN_HOSTS"

resolve_vm_ip() {
  gcloud compute instances describe "$VM_NAME" \
    --zone "$ZONE" --project "$PROJECT_ID" \
    --format='get(networkInterfaces[0].accessConfigs[0].natIP)' | tr -d '[:space:]'
}

ssh_bootstrap_phase() {
  local phase="$1" attempts="$2" timeout_seconds="$3"
  local attempt output rc user
  for ((attempt=1; attempt<=attempts; attempt++)); do
    echo "[ssh] ${phase} readiness attempt ${attempt}/${attempts} (timeout ${timeout_seconds}s)..."
    set +e
    output="$(timeout --signal=TERM --kill-after=10s "${timeout_seconds}s" \
      gcloud compute ssh "$VM_NAME" \
        --zone "$ZONE" --project "$PROJECT_ID" --quiet \
        --ssh-key-file="$SSH_KEY_PATH" \
        --ssh-key-expire-after="$SSH_KEY_EXPIRE_AFTER" \
        --ssh-flag='-F none' \
        --ssh-flag='-o ConnectTimeout=10' \
        --command='printf "SBB_SSH_READY:%s\\n" "$(id -un)"' 2>&1)"
    rc=$?
    set -e
    user="$(printf '%s\n' "$output" | sed -n 's/.*SBB_SSH_READY:\([A-Za-z0-9._-][A-Za-z0-9._-]*\).*/\1/p' | tail -n 1)"
    if [[ "$rc" == "0" && -n "$user" ]]; then
      SSH_USER="$user"
      SSH_READY=1
      echo "[ssh] SSH READY as remote user ${SSH_USER} (${phase})."
      return 0
    fi
    SSH_USER=""
    if [[ "$rc" == "124" || "$rc" == "137" ]]; then
      echo "[ssh] ${phase} attempt timed out while waiting for the GCE guest to accept the runner key."
    else
      echo "[ssh] ${phase} attempt failed with exit code ${rc}."
    fi
    if (( attempt < attempts )); then
      echo "[ssh] Waiting ${SSH_READY_SLEEP_SECONDS}s before retry..."
      sleep "$SSH_READY_SLEEP_SECONDS"
    fi
  done
  return 1
}

ssh_diagnostics() {
  echo "[ssh] Bootstrap diagnostics:"
  gcloud compute instances describe "$VM_NAME" --zone "$ZONE" --project "$PROJECT_ID" \
    --format='yaml(name,status,machineType,networkInterfaces[0].accessConfigs[0].natIP,metadata.items.key)' || true
  VM_IP="$(resolve_vm_ip || true)"
  if [[ -n "$VM_IP" ]]; then
    if timeout 8s bash -c "</dev/tcp/${VM_IP}/22" >/dev/null 2>&1; then
      echo "[ssh] TCP/22 is reachable at ${VM_IP}; failure is key/authentication or guest-agent processing."
    else
      echo "[ssh] TCP/22 is not reachable at ${VM_IP}; firewall, sshd, boot, or guest health may be involved."
    fi
  fi
}

echo "[ssh] Preparing temporary deployment identity."
if ! ssh_bootstrap_phase "normal" "$SSH_READY_ATTEMPTS" "$SSH_READY_TIMEOUT_SECONDS"; then
  ssh_diagnostics
fi

if [[ "$SSH_READY" != "1" ]]; then
  echo "[ssh] ERROR: VM never accepted the GitHub runner SSH key after bounded bootstrap."
  echo "[ssh] No release archive was uploaded and the historical database was not touched by this deployment."
  exit 1
fi

if [[ ! -s "$SSH_KEY_PATH" ]]; then
  echo "[ssh] ERROR: bootstrap reported success but the expected private key does not exist: $SSH_KEY_PATH"
  exit 1
fi
chmod 600 "$SSH_KEY_PATH"

VM_IP="$(gcloud compute instances describe "$VM_NAME" \
  --zone "$ZONE" --project "$PROJECT_ID" \
  --format='get(networkInterfaces[0].accessConfigs[0].natIP)' | tr -d '[:space:]')"
if [[ -z "$VM_IP" ]]; then
  echo "[ssh] ERROR: VM has no external NAT IP; direct transport cannot continue."
  exit 1
fi

echo "[ssh] Direct transport locked: ${SSH_USER}@${VM_IP} using ${SSH_KEY_PATH}."
SSH_OPTS=(
  -i "$SSH_KEY_PATH"
  -o BatchMode=yes
  -o IdentitiesOnly=yes
  -o "ConnectTimeout=${SSH_CONNECT_TIMEOUT_SECONDS}"
  -o ServerAliveInterval=15
  -o ServerAliveCountMax=4
  -o StrictHostKeyChecking=accept-new
  -o "UserKnownHostsFile=${KNOWN_HOSTS}"
  -o LogLevel=ERROR
)

# Prove the direct OpenSSH path before uploading. No gcloud SSH/SCP calls are
# allowed below this point; the same accepted key is reused for the full deploy.
echo "[ssh] Verifying direct OpenSSH reuse of the accepted key..."
DIRECT_READY="$(timeout --signal=TERM --kill-after=10s 45s \
  ssh "${SSH_OPTS[@]}" "${SSH_USER}@${VM_IP}" 'printf SBB_DIRECT_SSH_READY')" || {
    rc=$?
    echo "[ssh] ERROR: direct OpenSSH reuse failed after gcloud bootstrap (exit ${rc})."
    echo "[ssh] No release archive was uploaded and the historical database was not touched."
    exit "$rc"
  }
if [[ "$DIRECT_READY" != *"SBB_DIRECT_SSH_READY"* ]]; then
  echo "[ssh] ERROR: direct OpenSSH probe returned an unexpected response."
  exit 1
fi
echo "[ssh] DIRECT SSH READY. No further gcloud SSH propagation will occur."

# Collect bounded pre-change evidence while both original processes and logs remain intact.
vm_script() {
  timeout --signal=TERM --kill-after=10s 300s ssh "${SSH_OPTS[@]}" "${SSH_USER}@${VM_IP}" "$@"
}
vm_script 'bash -s' < "$ROOT/cloud/vm/CHECK-STATE.sh"
vm_script 'sudo bash -seu' <<'CHECK'
state=/var/lib/sports-big-board
mountpoint -q "$state"
[[ "$(findmnt -nro FSTYPE -M "$state")" == ext4 ]]
[[ -b /dev/disk/by-id/google-sports-big-board-data ]]
[[ "$(readlink -f "$(findmnt -nro SOURCE -M "$state")")" == "$(readlink -f /dev/disk/by-id/google-sports-big-board-data)" ]]
[[ -s "$state/cache/history.sqlite3" && ! -L "$state/cache" && ! -L "$state/cache/history.sqlite3" ]]
CHECK
export SBB_PROJECT_ID="$PROJECT_ID" SBB_ZONE="$ZONE" SBB_VM_NAME="$VM_NAME"
python3 "$SCRIPT_DIR/prepare_storage.py" "$TMP/media-mode"
MODE="$(cat "$TMP/media-mode")"
[[ "$MODE" == new || "$MODE" == existing ]]
vm_script "sudo bash -s -- $MODE" < "$ROOT/cloud/vm/MOUNT-STORAGE.sh"
REMOTE_READY=0
# A commissioned VM already owns its daily offsite job. Do not reprovision
# Storage or trigger another full upload on routine application releases.
if vm_script 'sudo -n grep -qx "Environment=SBB_BACKUP_BUCKET=sportsbigboard-sbb-backups" /etc/systemd/system/sports-big-board-backup.service.d/60-private-backup.conf && systemctl is-enabled --quiet sports-big-board-backup.timer'; then
  REMOTE_READY=existing
  echo "[deploy] Preserving existing daily private backup destination."
elif bash "$SCRIPT_DIR/ENABLE-PRIVATE-BACKUP.sh" --provision-only > "$TMP/provision" 2>&1; then
  REMOTE_READY=1
else
  echo "::warning::Private off-VM SQLite backups need operator access. Check VM Storage write scope and bucket permissions."
fi

echo "[upload] Uploading release archive over the established key..."
set +e
timeout --signal=TERM --kill-after=10s "${SSH_UPLOAD_TIMEOUT_SECONDS}s" \
  scp "${SSH_OPTS[@]}" "$ARCHIVE" "${SSH_USER}@${VM_IP}:${REMOTE_ARCHIVE}"
SCP_RC=$?
set -e
if [[ "$SCP_RC" != "0" ]]; then
  echo "[upload] ERROR: release upload failed or exceeded the ${SSH_UPLOAD_TIMEOUT_SECONDS}s transfer limit (exit ${SCP_RC})."
  echo "[upload] Historical database has not been touched."
  exit "$SCP_RC"
fi
echo "[upload] RELEASE UPLOAD COMPLETE."

echo "[remote] Starting v4 deployment and catalog preflight over the established key..."
timeout --signal=TERM --kill-after=30s "${SSH_REMOTE_TIMEOUT_SECONDS}s" \
  ssh "${SSH_OPTS[@]}" "${SSH_USER}@${VM_IP}" \
  "sudo env SBB_RELEASE_VERSION='$VERSION' SBB_RELEASE_SHA='$SHORT_SHA' SBB_REMOTE_ARCHIVE='$REMOTE_ARCHIVE' SBB_OFFSITE_READY='$REMOTE_READY' bash -s" <<'REMOTE'
set -euo pipefail
VERSION="${SBB_RELEASE_VERSION:?}"
SHA="${SBB_RELEASE_SHA:?}"
ARCHIVE="${SBB_REMOTE_ARCHIVE:?}"
APP_BASE="/opt/sports-big-board"
CURRENT_LINK="$APP_BASE/current"
STATE_DIR="/var/lib/sports-big-board"
HISTORY_DB="$STATE_DIR/cache/history.sqlite3"
exec 9>/run/lock/sbb-deploy.lock
flock -w 900 9
PREVIOUS="$(readlink -f "$CURRENT_LINK")"
mountpoint -q "$STATE_DIR"
mountpoint -q /var/lib/sbb-media-cache
[[ -s "$HISTORY_DB" && -d "$PREVIOUS" && -s "$ARCHIVE" ]]
RELEASE_DIR="$(mktemp -d "$APP_BASE/releases/v${VERSION}-${SHA}.XXXXXX")"
chmod 755 "$RELEASE_DIR"
# The deploy lock guarantees no concurrent owner of this volatile marker.
rm -f /run/sbb-standby-ready
WORK="$(mktemp -d /run/sbb-preflight.XXXXXX)"
MONITOR=""
STANDBY_UNIT=""
ROUTING_WARM=0
restore_primary(){
  if [[ "$ROUTING_WARM" == 1 ]]; then
    rm -f /run/sbb-standby-ready || return 1
    ROUTING_WARM=0
  fi
}
retire_standby(){
  if [[ -n "$STANDBY_UNIT" ]]; then
    systemctl stop "$STANDBY_UNIT" || echo "::warning::Check transient standby expiry."
    STANDBY_UNIT=""
  fi
}
finish_probes(){
  if [[ -n "$MONITOR" ]]; then
    touch "$WORK/done"
    wait "$MONITOR" || echo "::warning::Review the HTTPS samples for missed responses."
    MONITOR=""
    cat "$WORK/probes.log"
  fi
}
cleanup(){
  if restore_primary || rm -f /run/sbb-standby-ready; then
    retire_standby
  else
    echo "::warning::Caddy still has fallback routes. The transient listener expires automatically."
  fi
  rm -f /run/sbb-deploying "$ARCHIVE"
  finish_probes
  systemctl start sports-big-board-backup.timer || true
  rm -rf "$WORK"
}
trap cleanup EXIT
switch_link(){
  ln -sfn "$1" "$APP_BASE/.next-$SHA"
  mv -Tf "$APP_BASE/.next-$SHA" "$CURRENT_LINK"
}
rollback(){
  trap - ERR HUP TERM INT
  set +e
  echo "[deploy] Rolling back application only. Preserving catalog, WAL, SHM and all backups."
  if [[ "$(readlink -f "$CURRENT_LINK")" == "$RELEASE_DIR" ]]; then
    switch_link "$PREVIOUS"
    # Older builds cannot adopt a saved listener. An explicit stop releases
    # its file descriptor store. Caddy retries connection setup throughout.
    if [[ ! -f "$PREVIOUS/sbb_http_handoff.py" ]]; then
      systemctl stop sports-big-board-media-audit sports-big-board
      for unit in sports-big-board sports-big-board-media-audit; do
        rm -f "/etc/systemd/system/$unit.service.d/95-handoff.conf"
      done
      systemctl daemon-reload
    fi
    systemctl reset-failed sports-big-board sports-big-board-media-audit
    systemctl restart sports-big-board sports-big-board-media-audit
    curl --retry 8 --retry-delay 2 --retry-all-errors -fsS --max-time 8 http://127.0.0.1:8080/api/status >/dev/null
  fi
  exit 1
}
tar -xzf "$ARCHIVE" -C "$RELEASE_DIR"
chown -R root:root "$RELEASE_DIR"

# v5.5.0 invariant: AUDIT_ONLY_DATABASE_AUTHORITY must not dynamically dispatch
# through another wrapper that can restore/write locked links. Patch older source
# generations in the extracted release before Python starts. This is idempotent
# and fails closed if neither the old nor corrected contract is present.
python3 - "$RELEASE_DIR/sbb/database_authority.py" <<'PY'
from pathlib import Path
import sys
path=Path(sys.argv[1]); text=path.read_text(encoding='utf-8')
old='"event": self.repair_event_associations(force=False), "collection": self.repair_collection_associations(force=False)'
new='"event": _event_audit(self), "collection": _collection_audit(self)'
if old in text:
    path.write_text(text.replace(old,new,1),encoding='utf-8')
elif new not in text:
    raise SystemExit('database-authority audit-only contract not found')
PY

# A maintenance retry must not interrupt a healthy board or repeat a multi-GB
# scan. Compare all deployed inputs except known CI, test and maintenance files.
# The active release remains immutable. Only replace the standalone backup
# helper when both services are already on this exact running generation.
if [[ -s "$PREVIOUS/VERSION" && "$(cat "$PREVIOUS/VERSION")" == "$VERSION" ]] &&
   [[ -f /etc/systemd/system/sports-big-board.service.d/90-media-cache.conf ]] &&
   systemctl is-active --quiet sports-big-board-health-guard.timer &&
   curl -fsS --max-time 25 --retry 2 --retry-all-errors http://127.0.0.1:8080/api/status > "$WORK/main.json" &&
   curl -fsS --max-time 25 --retry 2 --retry-all-errors http://127.0.0.1:8091/status > "$WORK/audit.json" &&
   python3 -I "$RELEASE_DIR/cloud/vm/maintenance_match.py" "$PREVIOUS" "$RELEASE_DIR" "$WORK"; then
  echo "[deploy] Both services already match the verified runtime. Applying backup maintenance without restarting."
  install -D -m 0755 "$RELEASE_DIR/cloud/vm/backup_state.py" /usr/local/libexec/sbb-backup-next.py
  mv -f /usr/local/libexec/sbb-backup-next.py /usr/local/libexec/sbb-backup.py
  install -d /etc/systemd/system/sports-big-board-backup.service.d
  cat > /etc/systemd/system/sports-big-board-backup.service.d/20-backup-runner.conf <<'UNIT'
[Service]
ExecStart=
ExecStart=/usr/bin/python3 -I /usr/local/libexec/sbb-backup.py
UNIT
  systemctl daemon-reload
  systemctl enable --now sports-big-board-backup.timer
  rm -rf "$RELEASE_DIR"
  exit 0
fi
if systemctl is-active --quiet sports-big-board-backup; then
  echo "Backup in progress. Retry when complete."
  exit 1
fi
# Check an existing WAL snapshot while the old release continues to serve.
# Preserve the watchdog during the long scan. Disallow overlap with the backup.
systemctl stop sports-big-board-backup.timer
if systemctl is-active --quiet sports-big-board-backup; then exit 1; fi
PUBLIC_HOST="$(awk '/^[A-Za-z0-9.-]+[[:space:]]*\{/{print $1; exit}' /etc/caddy/Caddyfile)"
[[ -n "$PUBLIC_HOST" ]]
CHECKS="$RELEASE_DIR/cloud/vm/handoff_checks.py"
SWITCH="$RELEASE_DIR/cloud/vm/warm_switch.py"
# Validate routes with the standby marker absent. A reboot clears /run.
python3 -I "$SWITCH" configure /etc/caddy/Caddyfile "$WORK/Caddyfile"
caddy validate --config "$WORK/Caddyfile" --adapter caddyfile

python3 -I "$CHECKS" observe "$PUBLIC_HOST" "$WORK" 9>&- > "$WORK/probes.log" 2>&1 &
MONITOR=$!
DB_ID="$(stat -c '%d:%i' "$HISTORY_DB")"
runuser -u sportsbigboard -- /usr/bin/python3 -I "$RELEASE_DIR/cloud/vm/storage_preflight.py" --online
if ! runuser -u sportsbigboard -- env SBB_STATE_DIR="$STATE_DIR" \
  nice -n 10 ionice -c2 -n7 /usr/bin/python3 "$RELEASE_DIR/tools/ensure_history_v4.py" --state-dir "$STATE_DIR" --check-only --online \
  > "$WORK/catalog.json" 2> "$WORK/catalog.err"; then
  echo "::error::Catalog check failed. No automatic rebuild. Current release left online."
  python3 - "$WORK/catalog.json" <<'CHECK_REASON'
import json,sys
try:
    row=json.load(open(sys.argv[1])).get('before',{})
    print('Structural check:',row.get('reason'),row.get('structuralIssues'),row.get('foreignKeyViolations'))
except Exception:
    print('Structural inspection did not produce a report')
CHECK_REASON
  exit 1
fi
python3 - "$WORK/catalog.json" <<'CATALOG'
import sys, json
d = json.load(open(sys.argv[1]))
before = d.get('before') or {}
if before.get('sqliteOk') is not True or before.get('foreignKeyViolations') != 0:
    raise SystemExit('Integrity check failed. Keep the catalog and recovery points intact.')
if d.get('ok') is not True or not before.get('exists') or before.get('needsRebuild') is not False or not d.get('structuralOk'):
    raise SystemExit('Existing catalog failed structural checks. No automatic rebuild.')
print('[deploy] Structurally healthy normalized catalog preserved in place.')
CATALOG
# A different disk/database or an incompatible wire-up aborts before cutover.
[[ "$DB_ID" == "$(stat -c '%d:%i' "$HISTORY_DB")" ]]
runuser -u sportsbigboard -- /usr/bin/python3 -I "$RELEASE_DIR/cloud/vm/storage_preflight.py" --online
[[ -x "$APP_BASE/media-audit-venv/bin/python" ]]
"$APP_BASE/media-audit-venv/bin/python" -c 'import selenium'
command -v google-chrome-stable >/dev/null
# Exercise the installed driver on a local page before switching the release.
# Never start the repair queue or an external media request in the preflight.
runuser -u sportsbigboard -- env HOME="$STATE_DIR" SBB_AUDIT_CACHE_ROOT=/var/lib/sbb-media-cache \
  timeout 90s "$APP_BASE/media-audit-venv/bin/python" -I - "$RELEASE_DIR" "$STATE_DIR" <<'BROWSER'
from pathlib import Path
import sys
sys.path.insert(0,sys.argv[1])
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
import sbb_browser_space
options=Options()
for arg in ('--headless=new','--no-sandbox','--disable-dev-shm-usage','--disable-background-networking','--disable-component-update','--mute-audio'):
    options.add_argument(arg)
driver,tmp=sbb_browser_space.launch(webdriver,options,Path(sys.argv[2]))
try:
    driver.set_page_load_timeout(15)
    driver.get('data:text/html,<title>probe</title>')
    actual=Path(driver.capabilities['chrome']['userDataDir']).resolve()
    if driver.title!='probe' or actual!=Path(tmp.name)/'profile':
        raise SystemExit("Unexpected Chrome workspace")
finally:
    driver.quit()
    tmp.cleanup()
if Path(tmp.name).exists():
    raise SystemExit("Chrome workspace was not removed")
print("[resources] Chrome launch, separate cache disk and cleanup verified.")
BROWSER
systemctl is-active --quiet sports-big-board
systemctl is-active --quiet sports-big-board-media-audit
kill -0 "$MONITOR"
[[ -f "$WORK/main-ready" && -f "$WORK/audit-ready" && -f "$WORK/integrity-ready" && -f "$WORK/scores-ready" ]]
# Install the matcher once. Never reload the TLS listener to switch traffic.
python3 -I "$SWITCH" configure /etc/caddy/Caddyfile "$WORK/Caddyfile"
if ! cmp -s "$WORK/Caddyfile" /etc/caddy/Caddyfile; then
  caddy validate --config "$WORK/Caddyfile" --adapter caddyfile
  cp -p /etc/caddy/Caddyfile "$WORK/previous-caddy"
  cat "$WORK/Caddyfile" > /etc/caddy/Caddyfile
  if ! systemctl reload caddy; then
    cat "$WORK/previous-caddy" > /etc/caddy/Caddyfile
    systemctl reload caddy || true
    exit 1
  fi
fi
bash "$RELEASE_DIR/cloud/vm/INSTALL-HEALTH-GUARD.sh"
cat > /etc/sports-big-board/cache.env <<'CACHE'
SBB_MEDIA_CACHE_DIR=/var/lib/sbb-media-cache
SBB_MEDIA_CACHE_REQUIRE_MOUNT=1
SBB_MEDIA_CACHE_MAX_BYTES=12884901888
SBB_MEDIA_CACHE_TTL=86400
CACHE
cat > /etc/systemd/system/sports-big-board.service.d/90-media-cache.conf <<'UNIT'
[Unit]
After=var-lib-sbb\x2dmedia\x2dcache.mount
[Service]
EnvironmentFile=/etc/sports-big-board/cache.env
UNIT
install -d /etc/systemd/system/sports-big-board-backup.service.d
cat > /etc/systemd/system/sports-big-board-backup.service.d/10-storage.conf <<'UNIT'
[Unit]
ConditionPathIsMountPoint=/var/lib/sports-big-board
[Service]
TimeoutStartSec=90min
Nice=8
IOSchedulingClass=best-effort
IOSchedulingPriority=6
UNIT
rm -f /etc/systemd/system/sports-big-board-backup.service.d/20-backup-runner.conf
# The app gets its own rotation budget. Keep existing OS and backup logs intact.
if [[ "$(systemctl show systemd-journald@sbb.socket -p LoadState --value)" == loaded ]]; then
  install -d -m 0755 /etc/systemd/journald@sbb.conf.d
  cat > /etc/systemd/journald@sbb.conf.d/60-sbb-retention.conf <<'CONF'
[Journal]
SystemMaxUse=256M
SystemMaxFileSize=16M
RuntimeMaxUse=64M
MaxRetentionSec=7day
ForwardToSyslog=no
CONF
  log_setting=LogNamespace=sbb
  echo "[resources] Dedicated board journal, 256 MiB and 7-day retention."
else
  log_setting=
  echo "::warning::Journal namespace unavailable. Existing OS rotation and unit rate limits apply."
fi
for unit in sports-big-board sports-big-board-media-audit; do
  cat > "/etc/systemd/system/$unit.service.d/92-resources.conf" <<UNIT
[Service]
$log_setting
LogRateLimitIntervalSec=1min
LogRateLimitBurst=240
Environment=SBB_ACTIVITY_DIR=/run/sbb-viewer
UNIT
done
cat >> /etc/systemd/system/sports-big-board.service.d/92-resources.conf <<'UNIT'
RuntimeDirectory=sbb-viewer
RuntimeDirectoryMode=0700
UNIT
cat >> /etc/systemd/system/sports-big-board-media-audit.service.d/92-resources.conf <<'UNIT'
Environment=SBB_AUDIT_CACHE_ROOT=/var/lib/sbb-media-cache
# Keep idle capacity available for repairs. Favor the API under contention.
CPUWeight=50
UNIT
for unit in sports-big-board sports-big-board-media-audit; do
  cat > "/etc/systemd/system/$unit.service.d/95-handoff.conf" <<'UNIT'
[Service]
NotifyAccess=main
FileDescriptorStoreMax=1
Environment=SBB_KEEP_LISTENER=1
UNIT
done
systemctl daemon-reload
systemctl reset-failed sports-big-board sports-big-board-media-audit || true
# Start the verified release on private ports before retiring either
# original process. Serve core GETs, never launch a second worker fleet.
STANDBY_UNIT="sbb-standby-${SHA}-$$.service"
systemd-run --unit="$STANDBY_UNIT" --collect -p Type=exec \
  -p User=sportsbigboard -p Group=sportsbigboard -p NoNewPrivileges=yes \
  -p PrivateTmp=yes -p WorkingDirectory="$RELEASE_DIR" \
  -p EnvironmentFile=/etc/sports-big-board/sbb.env \
  -p EnvironmentFile=/etc/sports-big-board/cache.env \
  -p MemoryMax=448M -p RuntimeMaxSec=15min -p TimeoutStopSec=90s \
  /usr/bin/env SBB_RELEASE_STANDBY=1 SBB_CAPTURE_INTEGRITY=1 SBB_STATE_DIR="$STATE_DIR" HOME="$STATE_DIR" \
  "$APP_BASE/media-audit-venv/bin/python" -B "$RELEASE_DIR/sbb_release_standby.py"
python3 -I "$SWITCH" warm "$PUBLIC_HOST" "$VERSION"
touch "$WORK/switching"
ROUTING_WARM=1
touch /run/sbb-standby-ready
python3 -I "$SWITCH" tls-warm "$PUBLIC_HOST" "$VERSION"
# The saved socket queues *new* arrivals. A request already accepted by
# the old worker can still hold up server_close() for the entire stop
# timeout. Wait for a gap while the old process is still serving traffic.
python3 -I "$CHECKS" drain 8080
# The drain can run for minutes. Confirm the standby is still routing traffic.
python3 -I "$SWITCH" tls-warm "$PUBLIC_HOST" "$VERSION"
switch_start="$(date +%s)"
touch /run/sbb-deploying
trap rollback ERR HUP TERM INT
ln -sfn "$RELEASE_DIR" "$APP_BASE/.next-$SHA"
mv -Tf "$APP_BASE/.next-$SHA" "$CURRENT_LINK"
echo "[deploy] Moving the API to the verified release."
systemctl restart sports-big-board
echo "[deploy] API process replaced after $(( $(date +%s) - switch_start ))s."
healthy=0
LOCAL_HEALTH_ATTEMPTS="${SBB_LOCAL_HEALTH_ATTEMPTS:-180}"
for ((attempt=1; attempt<=LOCAL_HEALTH_ATTEMPTS; attempt++)); do
  if curl -fsS --max-time 5 http://127.0.0.1:8080/api/status > /run/sbb-deploy-sbb-health.json; then healthy=1; break; fi
  if ! systemctl is-active --quiet sports-big-board; then
    echo "[deploy] Backend service exited while waiting for local health (attempt ${attempt}/${LOCAL_HEALTH_ATTEMPTS})."
    break
  fi
  if (( attempt % 15 == 0 )); then
    echo "[deploy] Backend still starting (${attempt}/${LOCAL_HEALTH_ATTEMPTS}); waiting for bounded startup..."
  fi
  sleep 2
done
if [[ "$healthy" != "1" ]]; then
  echo "[deploy] Local backend health check failed."
  false
fi
LOCAL_VERSION="$(python3 -c 'import json; print(json.load(open("/run/sbb-deploy-sbb-health.json")).get("version", ""))' 2>/dev/null || true)"
if [[ "$LOCAL_VERSION" != "$VERSION" ]]; then
  echo "[deploy] Version mismatch: expected backend v${VERSION}, got v${LOCAL_VERSION:-UNKNOWN}."
  false
fi

# Restart audit only once the API is healthy. The existing systemd unit
# already runs the selected release. Never restart Caddy or reinstall Chrome
# as a side effect of an ordinary code rollout.
python3 -I "$CHECKS" drain 8091
systemctl restart sports-big-board-media-audit
curl -fsS --retry 10 --retry-delay 1 --retry-all-errors --max-time 10 http://127.0.0.1:8091/status > "$WORK/audit.json"
python3 - "$VERSION" "$WORK/audit.json" <<'CHECK_AUDIT'
import json,sys
data=json.load(open(sys.argv[2]))
if data.get("version")!=sys.argv[1] or not data.get('canonical') or not data.get("ok") or data.get('browserOwned') is not False:
    raise SystemExit("Wrong Media Audit runtime")
CHECK_AUDIT
for unit in sports-big-board sports-big-board-media-audit; do
  journalctl --namespace='*' -u "$unit" --since "@$switch_start" --no-pager -o cat | awk -v unit="$unit" '
    /[Ss]top.*timed out|Failed with result .timeout./ {timeout=1}
    /\[handoff\] listener inherited/ {inherited=1}
    END {
      print "[deploy]", unit, "inherited listener:", inherited+0, "stop timeout:", timeout+0
      if(timeout) print "::warning::Review service shutdown time for " unit
    }' || echo "::warning::Shutdown metrics unavailable for $unit."
  count="$(systemctl show "$unit" -p NFileDescriptorStore --value)"
  echo "[deploy] $unit saved listeners: ${count:-unreported}"
  if [[ -n "$count" && "$count" != 1 ]]; then
    echo "::warning::Listener retention unavailable. Caddy retry remains active."
  fi
done

# Only remove the standby route after both primaries actually respond
# and today's ribbon can be served. Leave the rollback trap armed.
python3 -I "$SWITCH" primary "$PUBLIC_HOST" "$VERSION"
restore_primary
python3 -I "$SWITCH" tls-primary "$PUBLIC_HOST" "$VERSION"
# Validate the public Caddy/TLS route from the VM too. A failure here rolls the
# symlink back before GitHub Pages can publish a frontend that points at a bad API.
PUBLIC_HOST="$(awk '/^[A-Za-z0-9.-]+[[:space:]]*\{/{print $1; exit}' /etc/caddy/Caddyfile 2>/dev/null || true)"
[[ -n "$PUBLIC_HOST" ]]
if [[ -n "$PUBLIC_HOST" ]]; then
  public_healthy=0
  for attempt in {1..12}; do
    if curl -fsS --max-time 8 "https://${PUBLIC_HOST}/api/status" > /run/sbb-deploy-sbb-public-health.json; then public_healthy=1; break; fi
    sleep 3
  done
  if [[ "$public_healthy" != "1" ]]; then
    echo "[deploy] Public HTTPS backend health check failed for $PUBLIC_HOST."
    false
  fi
  PUBLIC_VERSION="$(python3 -c 'import json; print(json.load(open("/run/sbb-deploy-sbb-public-health.json")).get("version", ""))' 2>/dev/null || true)"
  if [[ "$PUBLIC_VERSION" != "$VERSION" ]]; then
    echo "[deploy] Public backend version mismatch: expected v${VERSION}, got v${PUBLIC_VERSION:-UNKNOWN}."
    false
  fi
  if ! curl -fsS --max-time 10 "https://${PUBLIC_HOST}/api/media-audit/status" > /run/sbb-deploy-sbb-media-audit-public.json; then
    echo "[deploy] Public canonical Media Audit API health check failed."
    false
  fi
  python3 - <<'PY_AUDIT'
import json
x=json.load(open('/run/sbb-deploy-sbb-media-audit-public.json'))
assert x.get('ok') is True
assert x.get('canonical') is True
assert x.get('browserOwned') is False
print('PASS canonical Media Audit API is public and server-owned')
PY_AUDIT
fi
trap - ERR HUP INT TERM
finish_probes
retire_standby
systemctl enable --now sports-big-board-backup.timer
rm -f /run/sbb-deploying
systemctl start sports-big-board-health-guard.service
bash "$RELEASE_DIR/cloud/vm/INSTALL-TICKER.sh"
if [[ "$SBB_OFFSITE_READY" == 1 ]]; then
  if ! SBB_PROJECT_ID=sportsbigboard bash "$RELEASE_DIR/cloud/gcp/ENABLE-PRIVATE-BACKUP.sh" --install-on-vm; then
    echo "::warning::Backup verification failed. Review backup-health.json."
  fi
elif [[ "$SBB_OFFSITE_READY" == 0 ]]; then
  systemctl start --no-block sports-big-board-backup.service
fi
if ! curl -fsS --max-time 10 http://127.0.0.1:8080/api/health/ready; then
  echo "::warning::Health guard readiness needs attention."
fi
echo "[deploy] Backend v${VERSION}-${SHA} is healthy."
CURRENT_REAL="$(readlink -f "$CURRENT_LINK")"
mapfile -t RELEASES < <(find "$APP_BASE/releases" -mindepth 1 -maxdepth 1 -type d -printf '%T@ %p\n' | sort -nr | cut -d' ' -f2-)
count=0
for release in "${RELEASES[@]}"; do
  count=$((count+1))
  if (( count <= 4 )); then continue; fi
  [[ "$release" == "$CURRENT_REAL" ]] && continue
  rm -rf "$release"
done
REMOTE
