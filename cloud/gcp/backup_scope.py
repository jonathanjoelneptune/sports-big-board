"""One authorized GCE maintenance restart. No IAM, disk or address changes."""
import argparse
import json
import subprocess
import time

PROJECT, ZONE, VM = 'sportsbigboard', 'us-west2-b', 'sports-big-board'
DATA, MEDIA = VM + '-data', VM + '-media-cache'
READ = 'https://www.googleapis.com/auth/devstorage.read_only'
WRITE = 'https://www.googleapis.com/auth/devstorage.read_write'


class Guard(RuntimeError):
    pass


def require(ok, message):
    if not ok:
        raise Guard(message)


def api(kind, action, *args):
    try:
        proc = subprocess.run(['gcloud', 'compute', kind, action, *args, '--project', PROJECT,
                               '--format=json', '--quiet'], capture_output=True, text=True, timeout=480)
        require(proc.returncode == 0, f'{kind} {action} failed')
        return json.loads(proc.stdout) if action == 'describe' else None
    except (OSError, subprocess.SubprocessError, ValueError):
        raise Guard(f'{kind} {action} unavailable') from None


def instance(action='describe', *args):
    return api('instances', action, VM, '--zone', ZONE, *args)


def validate(vm):
    require(vm['status'] == 'RUNNING' and vm['name'] == VM, 'Expected running VM')
    address = api('addresses', 'describe', VM + '-ip', '--region', 'us-west2')
    ip = address.get('address')
    require(ip and address['status'] == 'IN_USE' and address['addressType'] == 'EXTERNAL'
            and vm['networkInterfaces'][0]['accessConfigs'][0]['natIP'] == ip,
            'Reserved external IP mismatch')
    attached = vm['disks']
    require(len(attached) == 3, 'Unexpected disk count')
    for name in (VM, DATA, MEDIA):
        disk = api('disks', 'describe', name, '--zone', ZONE)
        require(any(d.get('source') == disk['selfLink'] and d.get('boot', False) == (name == VM)
                    and d.get('mode') == 'READ_WRITE' for d in attached), 'Disk attachment mismatch')
        if name != MEDIA:
            snap = api('snapshots', 'describe', name + '-before-sbb-6119')
            require(snap['status'] == 'READY' and snap['sourceDiskId'] == disk['id'],
                    'Missing or mismatched recovery snapshot')
    require(len(vm['serviceAccounts']) == 1, 'Expected one attached identity')
    account = vm['serviceAccounts'][0]
    require(account.get('email'), 'Missing attached identity')
    return ip, account['email'], set(account['scopes'])


def recover():
    # Blocking stop can fail after GCE accepted it. Wait out that transition.
    for _ in range(60):
        try:
            state = instance()['status']
        except Exception:
            state = 'UNKNOWN'
        if state == 'RUNNING':
            return
        if state in ('TERMINATED', 'UNKNOWN'):
            instance('start')
            require(instance()['status'] == 'RUNNING', 'VM did not return to RUNNING')
            return
        time.sleep(3)
    raise Guard('VM transition timed out. Check VM status immediately.')


def run(apply=False):
    original = instance()
    ip, account, scopes = validate(original)
    if WRITE in scopes and READ not in scopes:
        print('Storage write scope already active. No restart needed.')
        return
    require(READ in scopes, 'Expected Storage read-only scope')
    desired = (scopes - {READ}) | {WRITE}
    if not apply:
        print('Preflight passed. Use --apply for one maintenance restart.')
        return
    print('Preflight passed. Starting maintenance restart.', flush=True)
    try:
        instance('stop')
        stopped = instance()
        require(stopped['status'] == 'TERMINATED' and stopped['id'] == original['id']
                and stopped['serviceAccounts'] == original['serviceAccounts'],
                'Identity or VM state changed before update')
        instance('set-service-account', '--service-account', account, '--scopes', ','.join(sorted(desired)))
    finally:
        recover()
    current = instance()
    require(current['id'] == original['id'] and validate(current) == (ip, account, desired),
            'VM returned with unexpected identity, IP or scopes')
    print('VM running. Reserved IP, disks, recovery snapshots, identity and scopes verified.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    try:
        run(parser.parse_args().apply)
    except Guard as exc:
        raise SystemExit(str(exc)) from None
    except Exception:
        raise SystemExit('Unexpected GCE response. Verify VM status.') from None
