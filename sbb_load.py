"""Coordinate optional background work without opening the catalog or calling HTTP."""
import json
import os
from pathlib import Path
import stat
import threading
import time

_lock = threading.Lock()
_last_note = {}
_cached = {}
FALLBACK = Path('/run/sbb-health-guard/health-guard.json')


def _marker(state):
    return Path(os.getenv('SBB_ACTIVITY_DIR') or state) / '.sbb-viewer'


def note_viewer(state):
    """Coalesce anonymous viewer pulses. Production uses a volatile /run directory."""
    if os.name != 'posix':
        return
    path = _marker(state)
    with _lock:
        now = time.monotonic()
        if now - _last_note.get(path, -60) < 8:
            return
        _last_note[path] = now
    try:
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW |
                               os.O_NONBLOCK, 0o600), 'wb') as stream:
            if stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                os.utime(stream.fileno(), None)
    except OSError:
        pass  # Same-process foreground protections continue to apply.


def _report(path, now):
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
                return {}
            report = json.loads(stream.read(65536))
            if isinstance(report, dict) and type(report.get('checkedAt')) in (int, float):
                if -5 <= now - report['checkedAt'] <= 180:
                    return report
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def pressure(state_dir):
    """A stale report cannot indefinitely suppress discovery. Storage latch wins."""
    if os.name != 'posix':
        return ''
    state = Path(state_dir)
    marker = _marker(state)
    key = state, marker
    tick = time.monotonic()
    with _lock:
        expires, reason = _cached.get(key, (0, ''))
        if tick < expires:
            return reason
        now = time.time()
        reports = (_report(state / 'health-guard.json', now), _report(FALLBACK, now))
        report = max(reports, key=lambda item: item.get('checkedAt', 0))
        reason = ''
        if (state / '.sbb-storage-pressure').exists() or report.get('storagePressure') is True:
            reason = 'storage-pressure'
        elif report.get('resourcePressure') is True:
            reason = 'resource-pressure'
        else:
            try:
                info = marker.lstat()
                if stat.S_ISREG(info.st_mode) and -2 <= now - info.st_mtime < 30:
                    reason = 'media-playback'
            except OSError:
                pass
        _cached[key] = (tick + 2, reason)
        return reason
