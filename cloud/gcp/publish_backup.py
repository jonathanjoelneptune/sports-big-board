"""Send the latest local SQLite set directly from the VM to private Storage.

The GitHub runner gets metadata only. GCS grants access to specific objects
for 45 minutes. URLs stay in memory and travel over the deployment SSH channel.
"""
from contextlib import closing
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

STATE = Path('/var/lib/sports-big-board')
NAMES = ['history.sqlite3', 'game-centers.sqlite3', 'canonical-shadow-v6.sqlite3']
SA = 'sbb-private-backup@sportsbigboard.iam.gserviceaccount.com'
BUCKET = 'sportsbigboard-sbb-backups'
BLOCK = 1024**2


def need(ok):
    if not ok:
        raise ValueError('Backup verification failed')


def url_path(url, name, stamp):
    parts = urlsplit(url)
    need(parts.scheme == 'https' and parts.netloc == 'storage.googleapis.com')
    need(parts.path == f'/{BUCKET}/sbb-backups/{stamp}/{name}' and 'X-Goog-Signature=' in parts.query)
    return parts.path + '?' + parts.query


def upload_and_compare(urls, name, stamp, path):
    digest = hashlib.sha256()
    count = path.stat().st_size
    with path.open('rb') as f:
        for block in iter(lambda: f.read(BLOCK), b''):
            digest.update(block)
        f.seek(0)
        with closing(http.client.HTTPSConnection('storage.googleapis.com', timeout=180)) as conn:
            conn.request('PUT', url_path(urls['PUT'][name], name, stamp), body=f,
                         headers={'x-goog-if-generation-match': '0', 'Content-Length': str(count)})
            # A retry can encounter an already published object. Never overwrite.
            result = conn.getresponse()
            need(result.status in (200, 201, 412))
    remote = hashlib.sha256()
    size = 0
    with closing(http.client.HTTPSConnection('storage.googleapis.com', timeout=180)) as conn:
        conn.request('GET', url_path(urls['GET'][name], name, stamp))
        response = conn.getresponse()
        need(response.status == 200)
        for block in iter(lambda: response.read(BLOCK), b''):
            size += len(block)
            need(size <= count)
            remote.update(block)
    need(size == count and remote.digest() == digest.digest())
    return {'bytes': count, 'sha256': digest.hexdigest()}


def latest(state):
    row = json.loads((state/'backup-health.json').read_text())
    need(row.get('status') in ('local_only', 'verified') and 0 <= time.time() - row['lastSuccessAt'] < 36*3600)
    need(re.fullmatch(r'\d{8}T\d{6}Z', row['backupId']))
    return row


def send(state, stamp, urls):
    backups = state/'backups'
    with (backups/'.backup.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        row = latest(state)
        need(row['backupId'] == stamp and row['status'] == 'local_only')
        files = {}
        for name in NAMES:
            src = backups / (name[:-8] + '-' + stamp + '.sqlite3')
            if name == NAMES[-1] and not src.exists():
                continue
            need(src.is_file() and src.resolve() == src and src.stat().st_size >= 512)
            files[name[:-8]] = upload_and_compare(urls, name, stamp, src)
        need(sum(details['bytes'] for details in files.values()) == row['bytes'])
        with tempfile.TemporaryDirectory(dir=backups) as tmp:
            manifest = Path(tmp)/'manifest.json'
            manifest.write_text(json.dumps({'backupId':stamp, 'files': files}, sort_keys=True))
            upload_and_compare(urls, manifest.name, stamp, manifest)
            now = int(time.time())
            row.update(status='verified', ok=True, remoteConfigured=True, remoteVerified=True,
                       error='', checkedAt=now, lastRemoteSuccessAt=now)
            report = Path(tmp)/'status.json'
            report.write_text(json.dumps(row, sort_keys=True))
            report.replace(state/'backup-health.json')


def sign(stamp, verb, names):
    args = ['gcloud', 'storage', 'sign-url', '--impersonate-service-account='+SA, '--duration=45m',
            '--path-style-url', '--region=us-west2', '--http-verb='+verb, '--format=json', '--quiet']
    if verb == 'PUT':
        args.append('--headers=x-goog-if-generation-match=0')
    args.extend(f'gs://{BUCKET}/sbb-backups/{stamp}/{name}' for name in names)
    result = subprocess.run(args, capture_output=True, timeout=120)
    need(result.returncode == 0)
    urls = {}
    for row in json.loads(result.stdout):
        url = row['signed_url']
        name = urlsplit(url).path.split('/')[-1]
        need(name in names)
        url_path(url, name, stamp)
        urls[name] = url
    need(set(urls) == set(names))
    return urls


def run():
    with tempfile.TemporaryDirectory() as tmp:
        def guest(mode, data=None):
            code = Path(__file__).read_text()
            if data is not None:
                code = 'SIGNED = json.loads(' + repr(json.dumps(data)) + ')\n' + code
                code = 'import json\n' + code
            result = subprocess.run(['gcloud','compute','ssh','sports-big-board','--zone=us-west2-b',
                '--project=sportsbigboard','--ssh-key-file='+tmp+'/key','--ssh-key-expire-after=15m',
                '--quiet','--command=sudo -n -u sportsbigboard /usr/bin/python3 -I - '+mode],
                input=code, capture_output=True, text=True, timeout=2400)
            need(result.returncode == 0)
            return result.stdout.strip()
        info = guest('latest')
        if info == 'verified':
            print('Latest local backup already verified offsite.')
            return
        need(re.fullmatch(r'\d{8}T\d{6}Z', info))
        names = NAMES + ['manifest.json']
        signed = {verb:sign(info, verb, names) for verb in ('PUT','GET')}
        need(guest('send', [info, signed]) == 'verified')
        print('Verified offsite objects and manifest for',info)


if __name__ == '__main__':
    os.umask(0o077)
    try:
        if len(sys.argv) == 1:
            run()
        elif sys.argv[1] == 'latest':
            need(not Path('/run/sbb-deploying').exists())
            row = latest(STATE)
            print('verified' if row['status'] == 'verified' else row['backupId'])
        elif sys.argv[1] == 'send':
            send(STATE, *SIGNED)
            print('verified')
        else:
            raise ValueError()
    except Exception as exc:
        sys.exit('Backup unavailable or verification failed: ' + type(exc).__name__)
