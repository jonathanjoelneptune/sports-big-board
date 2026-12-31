#!/usr/bin/env bash
# Run through the deployment SSH connection, after verified GCE recovery snapshots.
set -euo pipefail
mode="${1:?new or existing}"
state=/var/lib/sports-big-board
media=/var/lib/sbb-media-cache
data=/dev/disk/by-id/google-sports-big-board-data
cache=/dev/disk/by-id/google-sports-big-board-media-cache
[[ "$mode" == new || "$mode" == existing ]]
[[ -b "$data" && "$(findmnt -nro FSTYPE -M "$state")" == ext4 ]]
[[ "$(readlink -f "$data")" == "$(readlink -f "$(findmnt -nro SOURCE -M "$state")")" ]]
[[ "$(findmnt -nro FSTYPE -M /)" == ext4 ]]
root="$(readlink -f "$(findmnt -nro SOURCE -M /)")"
parent="/dev/$(lsblk -ndo PKNAME "$root")"
[[ -b "$parent" && "$(lsblk -ndo TYPE "$root")" == part && "$(cat "/sys/class/block/${root##*/}/partition")" == 1 ]]
[[ "$parent" != "$(readlink -f "$data")" ]]
for _ in {1..30}; do
    if [[ -b "$cache" ]] && (( $(blockdev --getsize64 "$data") >= 50*1024**3 && $(blockdev --getsize64 "$parent") >= 30*1024**3 )); then break; fi
    sleep 2
done
[[ -b "$cache" ]]
(( $(blockdev --getsize64 "$data") >= 50*1024**3 && $(blockdev --getsize64 "$parent") >= 30*1024**3 ))
if (( $(blockdev --getsize64 "$parent") - $(blockdev --getsize64 "$root") > 1024**3 )); then
    # Ubuntu also reserves space for EFI and boot partitions. On a replay
    # growpart reports NOCHANGE with exit code 1 even after a successful grow.
    if ! growth="$(growpart "$parent" 1 2>&1)"; then
        [[ "$growth" == NOCHANGE:* ]] || { echo "Root partition growth failed"; exit 1; }
    fi
    (( $(blockdev --getsize64 "$root") >= 28*1024**3 ))
fi
resize2fs "$root"
resize2fs "$data"
cache="$(readlink -f "$cache")"
[[ -b "$cache" && "$cache" != "$parent" && "$cache" != "$(readlink -f "$data")" ]]
[[ "$(lsblk -ndo TYPE "$cache")" == disk && "$(lsblk -nr -o NAME "$cache" | wc -l)" == 1 ]]
(( $(blockdev --getsize64 "$cache") == 20*1024**3 ))
[[ ! -L "$media" ]]
if [[ "$mode" == new ]]; then
    signatures="$(wipefs --no-act --noheadings --output TYPE "$cache")"
    [[ -z "$signatures" && -z "$(lsblk -ndo MOUNTPOINTS "$cache")" ]]
    mkfs.ext4 -m 1 -L sbb-media "$cache"
fi
[[ "$(blkid -s TYPE -o value "$cache")" == ext4 && "$(blkid -s LABEL -o value "$cache")" == sbb-media ]]
uuid="$(blkid -s UUID -o value "$cache")"
[[ "$uuid" =~ ^[a-f0-9-]+$ ]]
mkdir -p "$media"
if ! mountpoint -q "$media"; then
    [[ -z "$(find "$media" -mindepth 1 -print -quit)" && -z "$(lsblk -ndo MOUNTPOINTS "$cache")" ]]
fi
entry="$(awk -v m="$media" -v u="UUID=$uuid" '$2==m || $1==u {print $1,$2}' /etc/fstab)"
if [[ -z "$entry" ]]; then
    printf 'UUID=%s %s ext4 defaults,nofail,nodev,nosuid,noexec,x-systemd.device-timeout=15s 0 2\n' "$uuid" "$media" >> /etc/fstab
    systemctl daemon-reload
else
    [[ "$entry" == "UUID=$uuid $media" ]]
fi
mountpoint -q "$media" || mount "$media"
[[ "$(findmnt -nro UUID -M "$media")" == "$uuid" ]]
chown sportsbigboard:sportsbigboard "$media"
chmod 750 "$media"
df -h / "$state" "$media"
