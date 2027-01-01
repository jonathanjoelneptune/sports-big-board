#!/usr/bin/env python3
"""Verified daily SQLite copies and private GCS backups for Sports Big Board.

Run via the backup timer. SBB_BACKUP_BUCKET is a private bucket name. Set a
bucket lifecycle on sbb-backups/ for remote retention. Restore only to a new
directory with --restore YYYYmmddTHHMMSSZ --destination /path/to/new-dir.
"""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
import time
from urllib.parse import quote, urlencode

MIB = 1024**2
ID = re.compile(r"[0-9]{8}T[0-9]{6}Z")
FAMILIES = ('history', 'game-centers', 'canonical-shadow-v6')
COPY_LIMIT = 30 * 60
STALL_LIMIT = 3 * 60


class Failure(Exception):
    """Safe error codes. Never include credentials or provider responses."""


def room(directory, required=0):
    usage = shutil.disk_usage(directory)
    if usage.free < max(1024 * MIB, usage.total // 5) + required:
        raise Failure("insufficient_space")


def inspect_copy(src):
    # Validate only copies in a fresh private directory. Never change a live
    # connection's journal mode. The remote object must be self-contained.
    if not src.is_file() or src.stat().st_size < 512:
        raise Failure("empty_database")
    with closing(sqlite3.connect(src)) as db:
        if db.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
            raise Failure("not_standalone")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1").fetchone():
            raise Failure("missing_schema")
        if db.execute("PRAGMA quick_check").fetchall() != [('ok',)]:
            raise Failure("quick_check_failed")


def describe(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(MIB), b''):
            digest.update(chunk)
    return {'bytes': path.stat().st_size, 'sha256': digest.hexdigest()}


class CopyProgress:
    """Bound lock contention and repeated restarts separately from useful work."""
    def __init__(self, directory):
        self.directory = directory
        self.start = self.last_progress = time.monotonic()
        self.best = 0

    def __call__(self, status, remaining, count):
        now = time.monotonic()
        if now - self.start >= COPY_LIMIT:
            raise Failure("copy_timed_out")
        if count - remaining > self.best:
            self.best = count - remaining
            self.last_progress = now
        elif now - self.last_progress >= STALL_LIMIT:
            raise Failure("copy_stalled")
        room(self.directory)


def copy_db(source, dest):
    progress = CopyProgress(dest.parent)
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as db:
        # A separate commit can otherwise restart every incremental backup.
        # Hold one WAL snapshot only while copying. Never pin a rollback-mode
        # reader across steps, as that would block production commits.
        if db.execute("PRAGMA journal_mode").fetchone()[0] == "wal":
            db.execute("BEGIN")
            db.execute("SELECT count(*) FROM sqlite_master").fetchone()
        with closing(sqlite3.connect(dest)) as target:
            db.backup(target, pages=1024, progress=progress, sleep=0.2)
    inspect_copy(dest)
    return describe(dest)


class PrivateBucket:
    """Use the VM identity only. Upload immutable objects and limit memory use."""
    def __init__(self, bucket):
        if not re.fullmatch(r'[a-z0-9][a-z0-9_.-]{1,61}[a-z0-9]', bucket):
            raise Failure('invalid_bucket')
        self.base = '/storage/v1/b/' + bucket + '/o'

    @staticmethod
    def _headers():
        with closing(http.client.HTTPConnection("metadata.google.internal", timeout=5)) as conn:
            conn.request("GET", "/computeMetadata/v1/instance/service-accounts/default/token",
                         headers={"Metadata-Flavor": "Google"})
            response = conn.getresponse()
            if response.status != 200 or response.getheader('Metadata-Flavor') != 'Google':
                raise Failure("metadata_unavailable")
            token = json.loads(response.read(32768))['access_token']
        return {'Authorization': 'Bearer ' + token}

    def put(self, name, path):
        query = urlencode({'uploadType': 'media', 'name': name, 'ifGenerationMatch': 0})
        headers = self._headers()
        headers.update({'Content-Type': 'application/octet-stream', 'Content-Length': str(path.stat().st_size)})
        with closing(http.client.HTTPSConnection('storage.googleapis.com', timeout=120, blocksize=MIB)) as conn:
            with path.open('rb') as data:
                conn.request('POST', '/upload' + self.base + '?' + query, data, headers)
            response = conn.getresponse()
            if response.status not in (200, 201):
                raise Failure(f'upload_http_{response.status}')

    def _read(self, name, limit):
        uri = '/download' + self.base + '/' + quote(name, safe='') + '?alt=media'
        with closing(http.client.HTTPSConnection('storage.googleapis.com', timeout=120)) as conn:
            conn.request("GET", uri, headers=self._headers())
            response = conn.getresponse()
            if response.status != 200:
                raise Failure(f'download_http_{response.status}')
            while True:
                block = response.read(min(MIB, limit + 1))
                if not block:
                    break
                if len(block) > limit:
                    raise Failure("unexpected_size")
                limit -= len(block)
                yield block

    def get(self, name, path, limit):
        with path.open('xb') as data:
            for block in self._read(name, limit):
                room(path.parent, len(block))
                data.write(block)

    def verify(self, name, details):
        # Compare every downloaded byte with the standalone SQLite file that
        # passed quick_check, without requiring a second full copy on disk.
        digest = hashlib.sha256()
        size = 0
        for block in self._read(name, details['bytes']):
            size += len(block)
            digest.update(block)
        if size != details['bytes'] or digest.hexdigest() != details['sha256']:
            raise Failure("readback_mismatch")


def fetch_db(bucket, prefix, family, details, directory):
    name = family + '.sqlite3'
    dest = directory / name
    room(directory, details['bytes'])
    bucket.get(prefix + name, dest, details['bytes'])
    if describe(dest) != details:
        raise Failure("readback_mismatch")
    inspect_copy(dest)


def publish(bucket, backup_id, files, stage):
    prefix = 'sbb-backups/' + backup_id + '/'
    for family, details in files.items():
        name = family + '.sqlite3'
        bucket.put(prefix + name, stage / name)
        bucket.verify(prefix + name, details)
    # Only complete, downloaded and validated sets get a manifest.
    manifest = stage / 'manifest.json'
    manifest.write_text(json.dumps({'backupId': backup_id, 'files': files}, sort_keys=True))
    bucket.put(prefix + manifest.name, manifest)
    bucket.get(prefix + manifest.name, stage / 'readback.json', 16384)
    if (stage / 'readback.json').read_bytes() != manifest.read_bytes():
        raise Failure('manifest_mismatch')


def restore(bucket, backup_id, destination):
    if not ID.fullmatch(backup_id):
        raise Failure('invalid_backup_id')
    prefix = 'sbb-backups/' + backup_id + '/'
    # Never overlay a live directory. Incomplete restores are removed on error.
    destination.mkdir(mode=0o700, exist_ok=False)
    try:
        manifest = destination / 'manifest.json'
        bucket.get(prefix + manifest.name, manifest, 16384)
        doc = json.loads(manifest.read_text())
        files = doc['files']
        if (doc.get('backupId') != backup_id or not isinstance(files, dict)
                or not set(FAMILIES[:2]).issubset(files) or set(files).difference(FAMILIES)):
            raise Failure('invalid_manifest')
        for details in files.values():
            if type(details['bytes']) is not int or details['bytes'] < 512:
                raise Failure('invalid_size')
        room(destination, sum(v['bytes'] for v in files.values()))
        for family, details in files.items():
            fetch_db(bucket, prefix, family, details, destination)
    except Exception:
        shutil.rmtree(destination)
        raise


def prune(backups):
    def keep_three(family):
        daily = sorted(
            (p for p in backups.glob(f'{family}-????????T??????Z.sqlite3')
             if ID.fullmatch(p.stem[len(family)+1:]) and not p.is_symlink() and p.is_file()),
            reverse=True,
        )
        for path in daily[3:]:
            path.unlink(missing_ok=True)
    for family in ('history', 'game-centers'):
        keep_three(family)
    keep_three('canonical-shadow-v6')


def write_status(path, health):
    health['checkedAt'] = int(time.time())
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(health, sort_keys=True))
    tmp.replace(path)


def code(exc):
    return str(exc) if isinstance(exc, Failure) else type(exc).__name__


def backup(state, bucket_name):
    backups = state / 'backups'
    backups.mkdir(mode=0o700, exist_ok=True)
    with (backups / '.backup.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        health_path = state / 'backup-health.json'
        try:
            prior = json.loads(health_path.read_text())
            if not isinstance(prior, dict):
                prior = {}
        except (OSError, ValueError):
            prior = {}
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        health = dict(status='running', ok=False, backupId=stamp, bytes=0,
                      remoteConfigured=bool(bucket_name), remoteVerified=False, error='',
                      lastSuccessAt=prior.get('lastSuccessAt', 0),
                      lastRemoteSuccessAt=prior.get('lastRemoteSuccessAt', 0))
        write_status(health_path, health)
        try:
            sources = {f: state / 'cache' / (f + '.sqlite3') for f in FAMILIES[:2]}
            shadow = Path(os.environ.get('SBB_CANONICAL_DB_PATH') or state / 'canonical-shadow-v6.sqlite3').expanduser()
            if shadow.exists():
                sources['canonical-shadow-v6'] = shadow.resolve()
            if any(not p.is_file() for p in sources.values()):
                raise Failure('missing_catalog')
            if any((backups / f'{f}-{stamp}.sqlite3').exists() for f in sources):
                raise Failure("timestamp_collision")
            sizes = []
            for source in sources.values():
                with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as db:
                    sizes.append(db.execute('PRAGMA page_size').fetchone()[0] *
                                 db.execute('PRAGMA page_count').fetchone()[0])
            room(backups, sum(sizes) + MIB)
            with tempfile.TemporaryDirectory(prefix='.sbb-backup-', dir=backups) as tmp:
                stage = Path(tmp)
                files = {}
                health['copyAndCheckSec'] = {}
                for family, src in sources.items():
                    started = time.monotonic()
                    files[family] = copy_db(src, stage / (family + '.sqlite3'))
                    health['copyAndCheckSec'][family] = round(time.monotonic() - started, 2)
                health['bytes'] = sum(v['bytes'] for v in files.values())
                if bucket_name:
                    try:
                        publish(PrivateBucket(bucket_name), stamp, files, stage)
                        health['manifestSha256'] = describe(stage / 'manifest.json')['sha256']
                        health.update(remoteVerified=True, lastRemoteSuccessAt=int(time.time()))
                    except Exception as exc:
                        health['error'] = code(exc)
                for family in files:
                    (stage / (family + '.sqlite3')).rename(backups / f'{family}-{stamp}.sqlite3')
            health.update(lastSuccessAt=int(time.time()), ok=health['remoteVerified'],
                          status='verified' if health['remoteVerified'] else 'local_only')
            prune(backups)
        except Exception as exc:
            health.update(status='failed', error=code(exc), ok=False)
        write_status(health_path, health)
        return health


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--restore', metavar='BACKUP_ID')
    parser.add_argument('--destination', type=Path)
    args = parser.parse_args()
    if bool(args.restore) != bool(args.destination):
        parser.error('Use --restore with --destination')
    bucket = os.environ.get('SBB_BACKUP_BUCKET', '').strip()
    try:
        if args.restore:
            restore(PrivateBucket(bucket), args.restore, args.destination)
            print('Remote restore verified in new directory.')
            return 0
        health = backup(Path(os.environ.get('SBB_STATE_DIR', '/var/lib/sports-big-board')).resolve(), bucket)
        print(json.dumps(health, sort_keys=True))
        return 0 if health['ok'] or (not bucket and health['status'] == 'local_only') else 1
    except Exception as exc:
        print('Backup utility failed:', code(exc))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
