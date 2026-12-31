"""One-time Sports Big Board recovery plan. Idempotent GCE steps, no IAM changes."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

PROJECT, ZONE, VM = 'sportsbigboard', 'us-west2-b', 'sports-big-board'
DATA, MEDIA = VM + '-data', VM + '-media-cache'
POLICY = 'sbb-data-daily-7d'
REGION = ZONE[:-2]


class Unavailable(RuntimeError):
    pass


def api(*args):
    proc = subprocess.run(['gcloud', 'compute', *args, '--project', PROJECT,
                           '--format=json', '--quiet'], capture_output=True, text=True, timeout=1200)
    if proc.returncode:
        # Logs are public. Never print instance metadata, IAM principals or credentials.
        error = proc.stderr.lower()
        if 'was not found' in error or 'notfound' in error:
            raise FileNotFoundError(args[:2])
        reason = 'permission denied' if ('permission' in error or 'forbidden' in error) else 'command failed'
        raise Unavailable(f"{' '.join(args[:2])} {reason}")
    return json.loads(proc.stdout or '{}')


def maybe(*args):
    try:
        return api(*args)
    except FileNotFoundError:
        return None


def need(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def disk(name):
    return api('disks', 'describe', name, '--zone', ZONE)


def snapshot(item):
    name = item['name'] + '-before-sbb-6119'
    snap = maybe('snapshots', 'describe', name)
    if snap is None:
        print('[storage] Creating recovery snapshot', name, flush=True)
        api('snapshots', 'create', name, '--source-disk', item['name'], '--source-disk-zone', ZONE,
            '--storage-location', REGION)
        snap = api('snapshots', 'describe', name)
    need(snap['status'] == 'READY' and snap['sourceDiskId'] == item['id'],
         'Snapshot unavailable or belongs to a different volume')
    created = datetime.fromisoformat(snap['creationTimestamp'].replace('Z', '+00:00'))
    need(0 <= (datetime.now(timezone.utc) - created).total_seconds() <= 86400,
         'Recovery point is stale. Preserve it and review before retrying.')
    print('[storage] Snapshot READY', name)


def grow(item, target):
    if int(item['sizeGb']) < target:
        api('disks', 'resize', item['name'], '--size', f'{target}GB', '--zone', ZONE)
        item = disk(item['name'])
    need(int(item['sizeGb']) >= target, 'Capacity did not reach target')
    print('[storage]', item['name'], item['sizeGb'], 'GB')


def daily():
    current = disk(DATA).get('resourcePolicies', [])
    if current and not any(p.endswith('/' + POLICY) for p in current):
        print('::warning::Data disk has another policy. Review snapshot retention manually.')
        return
    if not current:
        if not maybe('resource-policies', 'describe', POLICY, '--region', REGION):
            api('resource-policies', 'create', 'snapshot-schedule', POLICY, '--region', REGION,
                '--daily-schedule', '--start-time=11:00', '--max-retention-days=7',
                '--on-source-disk-delete=keep-auto-snapshots', '--storage-location', REGION)
    cfg = api('resource-policies', 'describe', POLICY, '--region', REGION)['snapshotSchedulePolicy']
    need(cfg['retentionPolicy']['maxRetentionDays'] == 7 and
         cfg['schedule']['dailySchedule']['daysInCycle'] == 1, 'Unexpected snapshot policy')
    if not current:
        api('disks', 'add-resource-policies', DATA, '--zone', ZONE, '--resource-policies', POLICY)
    need(any(p.endswith('/' + POLICY) for p in disk(DATA).get('resourcePolicies', [])),
         'Snapshot schedule missing')
    print('[storage] Daily data snapshot schedule attached, seven days')


def validate_cache(media, data, root):
    need(media.get('labels', {}).get('sbb-purpose') == 'disposable-media' and
         int(media['sizeGb']) == 20 and media['id'] not in (data['id'], root['id']),
         'Refusing to use an unrelated cache device')


def plan():
    need((os.getenv('SBB_PROJECT_ID'), os.getenv('SBB_ZONE'), os.getenv('SBB_VM_NAME')) ==
         (PROJECT, ZONE, VM), 'Storage plan is scoped to the approved production VM')
    instance = api('instances', 'describe', VM, '--zone', ZONE)
    devices = {x['deviceName']: x for x in instance['disks']}
    boot = next(x for x in devices.values() if x.get('boot'))
    need(boot['source'].endswith('/disks/' + VM) and not devices[DATA].get('boot')
         and devices[DATA]['source'].endswith('/disks/' + DATA), 'Unexpected data or boot disk')
    scopes = {s.split('/')[-1] for acct in instance.get('serviceAccounts', []) for s in acct.get('scopes', [])}
    print('[backup] VM write scope available', bool(scopes & {'cloud-platform', 'devstorage.read_write', 'devstorage.full_control'}))
    data, root = disk(DATA), disk(VM)
    for item in (data, root):
        need(item['status'] == 'READY' and item['users'] == [instance['selfLink']], 'Unexpected disk attachment')
    need(data['selfLink'] == devices[DATA]['source'] and root['selfLink'] == boot['source'],
         'Disk source mismatch')
    media = maybe('disks', 'describe', MEDIA, '--zone', ZONE)
    created = media is None
    if media is not None:
        validate_cache(media, data, root)
        if MEDIA in devices:
            need(devices[MEDIA]['source'] == media['selfLink'] and media.get('users') == [instance['selfLink']],
                 'Unexpected media attachment')
        else:
            need(not media.get('users'), 'Cache disk in use elsewhere')
    else:
        need(MEDIA not in devices, 'Media device name already in use')
    if int(data['sizeGb']) < 50 or int(root['sizeGb']) < 30:
        snapshot(data)
        snapshot(root)
    grow(data, 50)
    grow(root, 30)
    try:
        daily()
    except (Unavailable, FileNotFoundError) as exc:
        print('::warning::Snapshot schedule needs operator access.', exc)
    if created:
        api('disks', 'create', MEDIA, '--zone', ZONE, '--size=20GB', '--type=pd-balanced',
            '--labels=sbb-purpose=disposable-media')
        media = disk(MEDIA)
        validate_cache(media, data, root)
    if MEDIA not in devices:
        need(not media.get('users'), 'Cache disk in use elsewhere')
        api('instances', 'attach-disk', VM, '--disk', MEDIA, '--device-name', MEDIA, '--zone', ZONE)
    else:
        need(devices[MEDIA]['source'] == media['selfLink'], 'Unexpected media attachment')
    need(disk(MEDIA)['users'] == [instance['selfLink']], 'Cache attachment not confirmed')
    return 'new' if created else 'existing'


if __name__ == '__main__':
    result = plan()
    Path(sys.argv[1]).write_text(result + '\n')
