#!/usr/bin/env bash
# Sports Big Board • read-only diagnostics for the board VM
# Run on sports-big-board in us-west2-b. Paste the entire block below in the
# VM's SSH terminal, or use bash CHECK-STATE.sh on that host.
# Uses sudo for service and journal visibility. No restart, cleanup, database
# query, configuration change, or external request. Prints only selected fields.
sudo -- /usr/bin/python3 -I -B - <<'SBB_VM_CHECK'
import os, json, re, shutil, datetime, subprocess, http.client, stat
from pathlib import Path
from collections import Counter
root=Path('/var/lib/sports-big-board')
cache=root/'cache'
media=cache/'media-v2529'
def run(*argv,timeout=12):
    try:
        result=subprocess.run(argv,capture_output=True,timeout=timeout,text=True,errors='replace')
        if result.returncode: return None
        return result.stdout.strip()
    except (OSError,subprocess.SubprocessError): return None
def fmt(v): return '%.1f MiB'%(v/1048576)
def stamp(ts): return datetime.datetime.fromtimestamp(ts,datetime.timezone.utc).isoformat(timespec='seconds')
print("SPORTS BIG BOARD   |   VM CHECK   |   UTC",stamp(datetime.datetime.now().timestamp()))
if not root.is_dir():
    raise SystemExit("State directory absent. Check the VM name and data disk mount.")
print("State volume mounted at expected path",os.path.ismount(root))
for folder in (Path('/'),root):
    d=shutil.disk_usage(folder)
    sv=os.statvfs(folder)
    print(folder,'free',fmt(d.free),'of',fmt(d.total),'read-only',bool(sv.f_flag & os.ST_RDONLY),'free inodes',sv.f_favail)
units=['sports-big-board.service','sports-big-board-media-audit.service','caddy.service','sports-big-board-backup.timer','sports-big-board-backup.service']
for unit in units:
    response=run('systemctl','show',unit,'--property=LoadState,ActiveState,SubState,Result,ExecMainStatus,NRestarts,ActiveEnterTimestamp,LastTriggerUSec')
    print(unit,(response or 'unknown').replace('\n',' '))
if not os.path.ismount(root):
    print("WARNING   The expected mount is missing. Verify disk attachment before any restart.")
print("Local HTTP probes")
for port,route in [(8080,'/api/status'),(8091,'/status')]:
    conn=http.client.HTTPConnection('127.0.0.1',port,timeout=5)
    try:
        conn.request('GET',route)
        res=conn.getresponse()
        print(port,route,'HTTP',res.status)
        if res.status==200:
            body=json.loads(res.read(2*1024*1024))
            print('  ',{k:body[k] for k in ('ok','version','generation','highlightlyConfigured','highlightlyRateLimited','youtubeConfigured','youtubeCooldownSeconds','openaiConfigured') if k in body and isinstance(body[k],(str,bool,int,float))})
            if isinstance(body.get('workMode'),dict):print("   mode",body['workMode'].get('mode'))
    except Exception as e: print(port,route,type(e).__name__)
    finally: conn.close()
print('Selected storage and worker settings')
try:
    for line in Path('/etc/sports-big-board/sbb.env').read_text().splitlines():
        if re.fullmatch(r'SBB_(?:MEDIA_CACHE_MAX_BYTES|MEDIA_CACHE_TTL|MEDIA_AUDIT_ROLLING_ENABLED|MEDIA_AUDIT_WORKERS|MEDIA_REPAIR_WORKERS|CANONICAL_DAY_SLATE_AUTHORITY|CANONICAL_SHADOW_ENABLED)=(?:[0-9]+|true|false|on|off)',line.strip(),re.I):print(line.strip())
except OSError: print('Settings unavailable')
print('Database and backup sizes')
for directory in (root,cache):
    for p in sorted(directory.glob('*.sqlite3*'))[:30]:
        try:
            s=p.lstat()
            if stat.S_ISREG(s.st_mode):print(p.name,fmt(s.st_size),stamp(s.st_mtime))
        except OSError: pass
for family in ('history','game-centers'):
    copies=sorted((root/'backups').glob(family+'-????????T??????Z.sqlite3'))
    print(family,'daily copies',len(copies),'latest',copies[-1].name if copies else 'none')
for directory in (root/'backups',media):
    size=run('du','-skx','--',str(directory),timeout=30)
    print(directory,'allocated',fmt(int(size.split()[0])*1024) if size else 'unknown')
if media.is_dir() and not media.is_symlink():
    counts=Counter()
    sizes=Counter()
    skipped=0
    for sub,dirs,files in os.walk(media,followlinks=False):
        for name in files:
            p=Path(sub)/name
            try:
                st=p.lstat()
                if not stat.S_ISREG(st.st_mode): continue
                key='nested chunk' if p.parent.name.endswith('.chunks') and p.suffix=='.part' else 'counted media' if p.parent==media and p.suffix in ('.mp4','.head','.tail') else 'other'
                counts[key]+=1
                sizes[key]+=st.st_size
            except OSError: skipped+=1
    for k in ('nested chunk','counted media','other'):print(k,counts[k],fmt(sizes[k]))
    if skipped:print('Changed or unreadable during scan',skipped)
print('Recent journal indicators   |   bounded sample per unit   |   no raw log text')
markers={'disk full':r'no space left|database or disk is full|enospc','disk I/O':r'disk i/o error|input/output error|read-only file system','database lock':r'database is locked|database table is locked','database integrity':r'malformed|database disk image|corrupt','memory':r'out of memory|oom.kill|killed process','permission':r'permission denied|operation not permitted','connection':r'connection refused|dial tcp|failed to connect','timeouts':r'timed out|timeout','upstream limit':r'\b429\b','worker exception':r'traceback|operationalerror|runtimeerror|modulenotfounderror'}
for unit in units[:3]+units[4:]+['kernel']:
    scope=['-k'] if unit=='kernel' else ['--namespace=*','-u',unit]
    data=run('journalctl',*scope,'-n','500','-o','short-iso','--no-pager','--since','14 days ago')
    if not data:print(unit,'no readable sample');continue
    lines=data.splitlines()
    print(unit,len(lines),'lines')
    for label,pattern in markers.items():
        hits=[x for x in lines if re.search(pattern,x,re.I)]
        if hits:print('  ',label,len(hits),'last',hits[-1].split()[0][:25])
print('End of check. Backup filenames alone cannot establish recoverability.')
SBB_VM_CHECK
