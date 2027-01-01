"""Validate the actual candidate listeners and the TLS routes before/after handoff."""
from datetime import datetime
import http.client
import json
from pathlib import Path
import re
import socket
import sys
import time
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from handoff_checks import prepare

# Only allow GETs that the temporary release serves. Keep control calls and
# non-board endpoints on the existing queue, never replay writes.
PATHS = ('/api/status /api/health/ready /api/ribbon-snapshot /api/ribbon-snapshot/bundle '
         '/api/integrity/status /api/history/ribbon /api/day-state /api/media /api/events/*/*/game-center')


BEGIN = '# BEGIN SBB standby GETs'
END = '# END SBB standby GETs'


def configure(text):
    # Own only these two blocks. Repeated installs must preserve other routes.
    if BEGIN in text or END in text:
        if text.count(BEGIN) != 2 or text.count(END) != 2:
            raise ValueError('Incomplete standby configuration')
        text, n = re.subn(r'^[ \t]*' + re.escape(BEGIN) + r'\n.*?^[ \t]*' +
                          re.escape(END) + r'\n', '', text, flags=re.M | re.S)
        if n != 2:
            raise ValueError('Malformed standby configuration')
    text = prepare(text)
    for port,paths in ((8080,PATHS),(8091,'/status')):
        # Inside handle_path the /api/media-audit prefix has already been stripped.
        pattern = re.compile(r'^([ \t]*)reverse_proxy 127\.0\.0\.1:'+str(port)+r' \{', re.M)
        def insert(match):
            indent = match[1]
            name = '@sbbGet'+str(port)
            fragment = [
                BEGIN, name+' {', '    method GET', '    path '+paths,
                '    file {', '        root /run', '        try_files /sbb-standby-ready',
                '    }', '}',
                f'reverse_proxy {name} 127.0.0.1:{10000+port} 127.0.0.1:{port} {{',
                '    lb_policy first', '    fail_duration 5s',
                '    lb_try_duration 2s', '    lb_try_interval 50ms', '}', END,
            ]
            return ''.join(indent+line+'\n' for line in fragment)+match[0]
        text, count = pattern.subn(insert, text)
        if count != 1:
            raise ValueError('Unknown Caddy routes')
    return text


def validate(data, kind, version, day):
    if data.get('ok') is not True:
        raise ValueError('Unhealthy response')
    if kind == 'ribbon':
        if data.get('date') != day or not isinstance(data.get('scoreRowsByLeague'), dict) or data.get('pending'):
            raise ValueError('No valid daily snapshot')
    elif kind == 'integrity':
        if data.get('installed') is not True or not data.get('version'):
            raise ValueError('Integrity worker route missing')
    elif data.get('version') != version:
        raise ValueError('Wrong server version')
    elif kind == 'audit' and (data.get('canonical') is not True or data.get('browserOwned') is not False
                              or data.get('storageReadError')):
        raise ValueError('Audit storage is not ready')


def probe(kind, mode, host, version, day):
    path = {'api':'/api/status','integrity':'/api/integrity/status','audit':'/api/media-audit/status',
            'ribbon':'/api/ribbon-snapshot?date='+day}[kind]
    if mode.startswith('tls'):
        conn = http.client.HTTPSConnection(host, timeout=6)
        conn._create_connection = lambda addr,timeout,*args: socket.create_connection(('127.0.0.1',443),timeout)
    else:
        port = 8091 if kind == 'audit' else 8080
        conn = http.client.HTTPConnection('127.0.0.1', port+(10000 if mode=='warm' else 0), timeout=6)
        if kind == 'audit':
            path = '/status'
    try:
        conn.request('GET',path)
        resp=conn.getresponse()
        if resp.status != 200 or (resp.getheader('X-SBB-Serving')=='standby') != (mode in ('warm','tls-warm')):
            raise ValueError('Unexpected serving process or HTTP status')
        data = json.loads(resp.read(4*1024*1024))
        validate(data,kind,version,day)
        return data
    finally:
        conn.close()


def verify(mode,host,version):
    if mode not in ('warm','tls-warm','primary','tls-primary'):
        raise ValueError('Invalid serving role')
    day = datetime.now(ZoneInfo('America/Los_Angeles')).date().isoformat()
    deadline=time.monotonic()+75
    for kind in ('api','audit','ribbon','integrity'):
        while True:
            started=time.monotonic()
            try:
                data=probe(kind,mode,host,version,day)
                print('[handoff]',mode,kind,'verified ms',round((time.monotonic()-started)*1000),
                      'games',data.get('scoreGameCount','-'),flush=True)
                break
            except (OSError, ValueError, http.client.HTTPException) as exc:
                if time.monotonic()>=deadline:
                    raise SystemExit(f'Candidate check failed: {mode} {kind} {type(exc).__name__}')
                time.sleep(.5)


if __name__=='__main__':
    action, target, output = sys.argv[1:]
    if action=='configure':
        Path(output).write_text(configure(Path(target).read_text()))
    else:
        verify(action, target, output)
