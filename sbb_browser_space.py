"""Disposable per-driver workspaces on the optional media volume only."""
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import time

PROFILE_MAX_AGE = 4 * 3600
PROFILE = re.compile(r'sbb-probe-([1-9][0-9]*)-[a-z0-9_]{8}')
MARKER = '.sbb-audit-temp'


def reap(work):
    """Retire only marked workspaces abandoned by a terminated audit process."""
    for folder in work.glob('sbb-probe-*'):
        match = PROFILE.fullmatch(folder.name)
        if not match or Path('/proc', match[1]).exists():
            continue
        try:
            info = folder.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or folder.is_mount():
                continue
            marker = (folder / MARKER).lstat()
            if not stat.S_ISREG(marker.st_mode) or marker.st_uid != os.getuid():
                continue
            if time.time() - marker.st_mtime > 300:
                shutil.rmtree(folder)
        except OSError:
            continue


def prepare(root, state):
    """Leave the audit API available if the cache disk goes away. Never spill to /."""
    if (not root.is_absolute() or root.resolve() != root or not root.is_mount()
            or root.stat().st_dev in (state.stat().st_dev, Path('/').stat().st_dev)):
        raise OSError('Audit workspace mount unavailable')
    work = root / 'work'
    work.mkdir(mode=0o700, exist_ok=True)
    if work.is_symlink() or work.stat().st_dev != root.stat().st_dev or work.stat().st_uid != os.getuid():
        raise OSError('Unsafe audit workspace')
    reap(work)
    usage = shutil.disk_usage(root)
    if usage.free < usage.total // 5 + 256 * 1024**2:
        raise OSError('Audit workspace at storage reserve')
    tmp = tempfile.TemporaryDirectory(dir=work, prefix=f'sbb-probe-{os.getpid()}-')
    (Path(tmp.name) / MARKER).touch(mode=0o600, exist_ok=False)
    return tmp


def launch(webdriver, options, state):
    """Keep Selenium Manager executables on the existing executable filesystem."""
    options.add_argument('--disk-cache-size=67108864')
    options.add_argument('--media-cache-size=33554432')
    root = os.getenv('SBB_AUDIT_CACHE_ROOT')
    if not root:
        return webdriver.Chrome(options=options), None
    from selenium.webdriver.chrome.service import Service
    tmp = prepare(Path(root), state)
    try:
        profile = Path(tmp.name) / 'profile'
        options.add_argument('--user-data-dir=' + str(profile))
        service = Service(env=dict(os.environ, TMPDIR=tmp.name, XDG_CACHE_HOME=tmp.name))
        return webdriver.Chrome(options=options, service=service), tmp
    except Exception:
        tmp.cleanup()
        raise
