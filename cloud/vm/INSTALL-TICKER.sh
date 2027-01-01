#!/usr/bin/env bash
# Run as root after the release symlink points to a healthy runtime.
set -euo pipefail
test -r /opt/sports-big-board/current/tools/refresh_sports_ticker_current.py
cat > /etc/systemd/system/sports-big-board-ticker.service <<'UNIT'
[Unit]
Description=Refresh Sports Big Board public ticker from official sources
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
User=sportsbigboard
Group=sportsbigboard
WorkingDirectory=/opt/sports-big-board/current
# Run the release selected when the service starts. Never source the API environment.
ExecStart=/usr/bin/env -i PATH=/usr/bin:/bin LC_ALL=C.UTF-8 SBB_TICKER_TRIGGER=vm_timer /usr/bin/python3 -BEs tools/refresh_sports_ticker_current.py --data-dir /var/cache/sbb-ticker
CacheDirectory=sbb-ticker
CacheDirectoryMode=0700
UMask=0077
TimeoutStartSec=150s
MemoryMax=256M
CPUQuota=35%
Nice=12
IOSchedulingClass=idle
PrivateTmp=yes
PrivateDevices=yes
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
InaccessiblePaths=-/etc/sports-big-board -/var/lib/sports-big-board -/var/lib/sbb-media-cache
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
CapabilityBoundingSet=
UNIT

cat > /etc/systemd/system/sports-big-board-ticker.timer <<'UNIT'
[Unit]
Description=Check for a due Sports Big Board ticker refresh

[Timer]
# The producer suppresses repeats within 17 minutes of a verified edition.
# A failed attempt leaves checkedAt untouched so the next tick retries it.
OnActiveSec=10s
OnUnitActiveSec=5min
AccuracySec=2s
Unit=sports-big-board-ticker.service

[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable sports-big-board-ticker.timer
systemctl restart sports-big-board-ticker.timer
systemctl is-active --quiet sports-big-board-ticker.timer
