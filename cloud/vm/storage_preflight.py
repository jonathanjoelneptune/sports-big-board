#!/usr/bin/env python3
"""Validate live storage without mutating it. Offline mode can also trim old caches."""
import argparse
from contextlib import closing
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'sbb'))
from media_storage import ActiveStreams, MediaStorage

GIB = 1024 ** 3
STATE = Path('/var/lib/sports-big-board')


def verify_layout(state):
    db = state / 'cache' / 'history.sqlite3'
    if not os.path.ismount(state) or state.resolve() != state:
        raise RuntimeError("Expected data volume is not mounted")
    if not db.is_file() or db.resolve() != db or db.stat().st_size < 4096:
        raise RuntimeError("Existing history catalog missing or unsafe")
    if db.stat().st_dev != state.stat().st_dev:
        raise RuntimeError("Catalog is on the wrong device")
    return db


def trim(state, dedicated):
    root = state / 'cache' / 'media-v2529'
    if not root.exists():
        return 0
    if root.resolve() != root or root.stat().st_dev != state.stat().st_dev:
        raise RuntimeError('Unexpected legacy media location')
    store = MediaStorage(root, state, 0 if dedicated else GIB, 86400, threading.RLock(), {}, {}, ActiveStreams())
    stats = store.cleanup()
    if stats['storageError']:
        raise RuntimeError("Could not safely enforce the cache budget")
    return stats['evictedBytes']


def check(db):
    with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True, timeout=5)) as conn:
        conn.execute("PRAGMA query_only=ON")
        # The immediately following ensure_history_v4 --check-only runs the
        # full SQLite page and foreign key checks. Do not scan every page twice.
        if not conn.execute("SELECT 1 FROM history_catalog_meta LIMIT 1").fetchone():
            raise RuntimeError("Missing catalog schema metadata")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dedicated', action='store_true')
    ap.add_argument('--online', action='store_true')
    options = ap.parse_args()
    for unit in (() if options.online else ('sports-big-board', 'sports-big-board-media-audit', 'sports-big-board-backup')):
        result = subprocess.check_output(['systemctl', 'show', unit, '-p', 'ActiveState', '--value'], text=True)
        if result.strip() not in ('inactive', 'failed'):
            raise RuntimeError('A catalog writer is still running')
    db = verify_layout(STATE)
    if not options.online:
        print('[storage] Disposable media bytes released', trim(STATE, options.dedicated), flush=True)
    usage = shutil.disk_usage(STATE)
    needed = max(GIB, usage.total // 5, db.stat().st_size + GIB // 2)
    print('[storage] Available bytes', usage.free, 'required', needed, flush=True)
    if usage.free < needed:
        raise RuntimeError('Insufficient headroom. Expand the data volume before retrying')
    check(db)
    print('[storage] Existing catalog opened read-only. Starting full integrity check.')


if __name__ == '__main__':
    main()
