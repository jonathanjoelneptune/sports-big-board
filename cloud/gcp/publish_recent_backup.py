"""Bootstrap the SBB private destination from the VM's verified local set.

Runs as sportsbigboard with the same Storage client as the daily timer. No
policy changes, no credential export, no changes to existing buckets or DBs.
"""
import fcntl
import http.client
import json
import os
from pathlib import Path
import runpy
import stat
import tempfile
import time

PROJECT = 'sportsbigboard'
BUCKET = 'sportsbigboard-sbb-backups'
STATE = Path('/var/lib/sports-big-board')
LIFECYCLE = {'rule': [{'action': {'type': 'Delete'},
                       'condition': {'age': 14, 'matchesPrefix': ['sbb-backups/']}}]}
SPEC = {'name': BUCKET, 'location': 'US-WEST2', 'storageClass': 'STANDARD',
        'iamConfiguration': {'uniformBucketLevelAccess': {'enabled': True},
                             'publicAccessPrevention': 'enforced'},
        'lifecycle': LIFECYCLE, 'labels': {'sbb-purpose': 'private-backup'},
        'softDeletePolicy': {'retentionDurationSeconds': '0'}}


def require(ok, reason):
    if not ok:
        raise SystemExit(reason)


def project_number():
    conn = http.client.HTTPConnection('metadata.google.internal', timeout=5)
    try:
        def field(key):
            conn.request('GET', '/computeMetadata/v1/project/' + key,
                         headers={'Metadata-Flavor': 'Google'})
            response = conn.getresponse()
            require(response.status == 200 and response.getheader('Metadata-Flavor') == 'Google',
                    'Project metadata unavailable')
            return response.read(256).decode('ascii').strip()
        require(field('project-id') == PROJECT, 'Wrong project')
        number = field('numeric-project-id')
        require(number.isdigit(), 'Invalid project number')
        return number
    finally:
        conn.close()


def bucket_api(client, create=False):
    conn = http.client.HTTPSConnection('storage.googleapis.com', timeout=30)
    try:
        headers = client._headers()
        if create:
            headers['Content-Type'] = 'application/json'
            conn.request('POST', '/storage/v1/b?project=' + PROJECT, json.dumps(SPEC), headers)
        else:
            conn.request('GET', '/storage/v1/b/' + BUCKET, headers=headers)
        response = conn.getresponse()
        if not create and response.status == 404:
            return None
        action = 'create' if create else 'inspect'
        require(response.status in (200, 201), f'Backup service cannot {action} bucket (HTTP {response.status})')
        return json.loads(response.read(65536))
    finally:
        conn.close()


def destination(client, number, request=bucket_api):
    meta = request(client)
    if meta is None:
        request(client, create=True)
        meta = request(client)
    require(meta, 'Bucket unavailable')
    iam = meta.get('iamConfiguration', {})
    require(meta.get('name') == BUCKET and str(meta.get('projectNumber')) == number
            and meta.get('location', '').upper() == SPEC['location']
            and meta.get('labels') == SPEC['labels']
            and iam.get('publicAccessPrevention') == 'enforced'
            and iam.get('uniformBucketLevelAccess', {}).get('enabled') is True
            and meta.get('storageClass') == 'STANDARD'
            and not meta.get('versioning', {}).get('enabled')
            and not int(meta.get('softDeletePolicy', {}).get('retentionDurationSeconds', 0))
            and meta.get('lifecycle') == LIFECYCLE and not meta.get('retentionPolicy'),
            'Private destination settings mismatch')
    print('Verified project, private bucket, region and 14-day lifecycle.', flush=True)


def publish_existing(api, state, ensure=destination):
    backups = state / 'backups'
    health_file = state / 'backup-health.json'
    require(not backups.is_symlink() and not health_file.is_symlink(), 'Unsafe backup path')
    with (backups / '.backup.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        health = json.loads(health_file.read_bytes())
        stamp = health['backupId']
        require(health['status'] == 'local_only' and api['ID'].fullmatch(stamp)
                and not health.get('remoteConfigured') and not health.get('error')
                and 0 <= time.time() - health['lastSuccessAt'] <= 6 * 3600, 'Need fresh verified local copy')
        sources = {f: backups / (f + '-' + stamp + '.sqlite3') for f in api['FAMILIES']}
        before = {key: file.lstat() for key, file in sources.items()}
        require(all(stat.S_ISREG(row.st_mode) and row.st_size >= 512 and
                    row.st_mtime <= health['lastSuccessAt'] + 1 for row in before.values())
                and sum(row.st_size for row in before.values()) == health['bytes'], 'Local set changed')
        client = api['PrivateBucket'](BUCKET)
        ensure(client, project_number())
        with tempfile.TemporaryDirectory(dir=backups, prefix='.sbb-publish-') as td:
            temp = Path(td)
            for family, file in sources.items():
                os.link(file, temp / (family + '.sqlite3'), follow_symlinks=False)
            # The local backup job already checked these standalone SQLite files.
            # Hash the same inodes and read back every remote byte before success.
            files = {f: api['describe'](file) for f, file in sources.items()}
            def identity(record):
                return record.st_dev, record.st_ino, record.st_size, record.st_mtime_ns
            require(all(identity(before[f]) == identity(file.lstat()) ==
                        identity((temp / (f + '.sqlite3')).lstat()) for f, file in sources.items()),
                    'Local set changed during verification')
            print('Rechecked three database files. Beginning upload and readback.', flush=True)
            api['publish'](client, stamp, files, temp)
        health.update(ok=True, status='verified', remoteConfigured=True,
                      remoteVerified=True, lastRemoteSuccessAt=int(time.time()))
        api['write_status'](health_file, health)
        print('Verified private copy and manifest:', stamp, health['bytes'], 'bytes', flush=True)


if __name__ == '__main__':
    os.umask(0o077)
    require(os.geteuid() != 0 and STATE.is_mount(), 'Require mounted state and service user')
    api = runpy.run_path('/usr/local/libexec/sbb-backup.py')
    try:
        publish_existing(api, STATE)
    except api['Failure'] as exc:
        raise SystemExit('Backup client: ' + str(exc)) from None
    except Exception as exc:
        raise SystemExit('Backup preparation: ' + type(exc).__name__) from None
