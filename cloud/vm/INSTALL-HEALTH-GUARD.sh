#!/usr/bin/env bash
# Run as root after installing the main and optional audit service units.
set -euo pipefail
SOURCE="$(cd "$(dirname "$0")" && pwd)/health_guard.py"
install -D -o root -g root -m 0755 "$SOURCE" /usr/local/libexec/sbb-health-guard.py

# Bound automatic crash restarts too. A timer cannot prevent a 3-second service loop.
for service in sports-big-board sports-big-board-media-audit; do
    install -d -m 0755 "/etc/systemd/system/${service}.service.d"
    cat > "/etc/systemd/system/${service}.service.d/health-guard.conf" <<'UNIT'
[Unit]
ConditionPathIsMountPoint=/var/lib/sports-big-board
StartLimitIntervalSec=600
StartLimitBurst=5

[Service]
RestartSec=20s
UNIT
done

cat >> /etc/systemd/system/sports-big-board.service.d/health-guard.conf <<'UNIT'
Environment=SBB_HEALTH_GUARD_REQUIRED=1
UNIT

cat > /etc/systemd/system/sports-big-board-health-guard.service <<'UNIT'
[Unit]
Description=Sports Big Board local health check and bounded recovery
After=local-fs.target
ConditionPathExists=!/run/sbb-deploying

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 -I /usr/local/libexec/sbb-health-guard.py
TimeoutStartSec=35
StateDirectory=sbb-health-guard
StateDirectoryMode=0700
RuntimeDirectory=sbb-health-guard
RuntimeDirectoryMode=0755
RuntimeDirectoryPreserve=yes
ProtectSystem=full
NoNewPrivileges=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectHome=yes
RestrictAddressFamilies=AF_INET AF_UNIX
IPAddressDeny=any
IPAddressAllow=localhost
UNIT

cat > /etc/systemd/system/sports-big-board-health-guard.timer <<'UNIT'
[Unit]
Description=Check Sports Big Board every minute

[Timer]
OnCalendar=*-*-* *:*:00
AccuracySec=2s
Unit=sports-big-board-health-guard.service

[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable --now sports-big-board-health-guard.timer
