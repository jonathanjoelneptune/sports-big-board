"""Sports Big Board v5.2.3 — materialized Historical Database Audit.

The Backend Inspector is a viewer, not an analysis job.  A daemon periodically
materializes the catalog audit into a full gzip checkpoint and an SQLite overlay.
Interactive /api/history/audit requests filter/paginate that in-memory snapshot and
never scan the live 8k+ game / 28k+ asset database.
"""
from __future__ import annotations

import copy
import gzip
import json
import os
import re
import sqlite3
import sys
import threading
import time
import zlib
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qs, urlparse

VERSION = "5.2.3-backend-snapshot-1"
_STATE_DIR = Path(os.environ.get("SBB_STATE_DIR") or (Path.home() / ".sports-big-board")).expanduser()
_SNAPSHOT_PATH = _STATE_DIR / "backend-audit-snapshot-v523.json.gz"
_INSTALL_LOCK = threading.Lock()
_CACHE_LOCK = threading.RLock()
_BUILD_LOCK = threading.Lock()
_INSTALLED = False
_SERVER = None
_STOP = threading.Event()
_CACHE = {"generatedAt": 0.0, "base": {}, "rows": [], "total": 0, "stamps": {}, "fullAt": 0}
_STATE = {
    "version": VERSION,
    "installed": False,
    "ready": False,
    "building": False,
    "generatedAt": 0.0,
    "rows": 0,
    "buildMs": 0,
    "lastError": "",
    "served": 0,
    "liveFallbacks": 0,
}


def _overlay_path():
    return _SNAPSHOT_PATH.with_suffix(".changes.sqlite3")


def _sorted(rows):
    ordered = sorted(rows, key=lambda r: (r['league'], r['eventId']))
    ordered.sort(key=lambda r: r['date'], reverse=True)
    return ordered


def _summary(repo, old, previous, rows, changed, deleted, incremental):
    """Apply the same additive counters to just the outgoing and incoming rows."""
    if not incremental or len(changed) + len(deleted) > len(rows) // 3:
        return repo._audit_summary(rows, len(rows))
    before = [previous[k] for k in deleted | changed.keys() if k in previous]
    summary = copy.deepcopy(old['base']['summary'])

    def add(target, delta, sign):
        for key, value in delta.items():
            if isinstance(value, dict):
                add(target.setdefault(key, {}), value, sign)
            elif isinstance(value, int):
                target[key] = target.get(key, 0) + sign * value

    add(summary, repo._audit_summary(before, len(before)), -1)
    add(summary, repo._audit_summary(changed.values(), len(changed)), 1)
    for name in ('greenCoverageByLeague', 'coverageCompleteByLeague'):
        summary[name] = {k:v for k,v in summary[name].items() if v['games']}
    summary['effectiveStatuses'] = {k:v for k,v in summary['effectiveStatuses'].items() if v}
    return summary


def _load_overlay(checkpoint):
    """Never combine a different checkpoint with a stale or partial overlay."""
    if not _overlay_path().is_file():
        return checkpoint
    with closing(sqlite3.connect(_overlay_path(), timeout=1)) as db:
        db.execute("BEGIN")
        header = json.loads(db.execute("SELECT data FROM header WHERE id=1").fetchone()[0])
        if header['checkpointAt'] != checkpoint['generatedAt']:
            return checkpoint
        rows = {r['canonicalEventKey']: r for r in checkpoint['rows']}
        stamps = dict(checkpoint['stamps'])
        for key, stamp, data in db.execute("SELECT event,stamp,data FROM changes"):
            if data is None:
                rows.pop(key, None)
                stamps.pop(key, None)
            else:
                item = json.loads(gzip.decompress(data))
                if item['canonicalEventKey'] != key or not stamp:
                    raise ValueError('Mismatched Inspector row')
                rows[key] = item
                stamps[key] = stamp
        if len(rows) != header['total'] or rows.keys() != stamps.keys():
            raise ValueError('Incomplete Inspector overlay')
        return dict(header, rows=_sorted(rows.values()), stamps=stamps)


def _persist_overlay(payload, changed, deleted, previous):
    """Write only changed games, tombstones and a single atomic summary.

    SQLite owns this disposable file, separate from the live catalog. No
    uncommitted or half-written updates are visible after a restart.
    """
    header = {k:v for k,v in payload.items() if k not in ('rows','stamps')}
    def updates():
        for key, row in changed.items():
            data = json.dumps(row,ensure_ascii=False,separators=(',',':'),default=str).encode()
            yield key, payload['stamps'][key], gzip.compress(data,compresslevel=1)
        for key in deleted:
            yield key, None, None
    with closing(sqlite3.connect(_overlay_path(), timeout=1)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS header(id INTEGER PRIMARY KEY, data TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS changes(event TEXT PRIMARY KEY, stamp TEXT, data BLOB)")
        old = db.execute("SELECT data FROM header WHERE id=1").fetchone()
        if previous is None:
            db.execute("DELETE FROM changes")
        elif not old or json.loads(old[0])['generatedAt'] != previous:
            raise ValueError("Inspector overlay changed or missing")
        db.executemany("INSERT OR REPLACE INTO changes VALUES(?,?,?)", updates())
        db.execute("INSERT OR REPLACE INTO header VALUES(1,?)",
                   (json.dumps(header,separators=(',',':'),default=str),))


# The writer stores one compact JSON object, with rows at the end. Parsing the
# entire archive in json.load() holds the GIL across every game and media asset.
# Keep the on-disk format readable by existing releases while decoding batches.
_CHECKPOINT_BLOCK = 128 * 1024


def _read_checkpoint(fh):
    marker = b',"rows":['
    header = bytearray()
    offset = 0
    while header.find(marker, offset) < 0:
        offset = max(0, len(header) - len(marker) + 1)
        chunk = fh.read(_CHECKPOINT_BLOCK)
        if not chunk:
            # Older snapshots written with whitespace or other field order.
            return json.loads(header)
        header.extend(chunk)
    meta, _, rest = header.partition(marker)
    del header
    try:
        result = json.loads(meta + b'}')
    except json.JSONDecodeError:
        # The first "rows" belonged to a different, nested object.
        return json.loads(meta + marker + rest + fh.read())
    rows = []
    while True:
        if _STOP.is_set():
            raise InterruptedError("Inspector stopping")
        chunk = fh.read(_CHECKPOINT_BLOCK)
        if not chunk:
            # Require the closing object as well as the array. gzip has also
            # validated the stream checksum by this point.
            tail = json.loads(b'{"rows":[' + rest)
            rows.extend(tail.pop('rows'))
            result.update(tail)
            if 'total' in result and len(rows) != int(result['total']):
                raise ValueError("Incomplete Inspector snapshot")
            result['rows'] = rows
            return result
        rest.extend(chunk)
        # A split hint, never the parser. A nested date field cannot form a
        # complete top-level array, so retry an earlier boundary in that case.
        end = len(rest)
        for _ in range(4):
            end = rest.rfind(b'},{"date":', 0, end)
            if end < 0:
                break
            try:
                batch = json.loads(b'[' + rest[:end+1] + b']')
            except json.JSONDecodeError:
                continue
            rows.extend(batch)
            del rest[:end+2]
            break


def _load_disk():
    global _CACHE
    try:
        started = time.perf_counter()
        with gzip.open(_SNAPSHOT_PATH, "rb") as fh:
            payload = _read_checkpoint(fh)
        if not isinstance(payload, dict) or not isinstance(payload.get("rows"), list):
            return False
        checkpoint_at = payload['generatedAt']
        try:
            payload = _load_overlay(payload)
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, EOFError, zlib.error):
            # Keep the last complete checkpoint and rebuild the damaged overlay.
            _STATE['lastError'] = 'Inspector overlay unreadable; recovering from checkpoint'
        # A classifier change does not touch the catalog or its revision stamps.
        # Only the hosted chapter service can now grant Gold. Keep the merged
        # rows for overlay accounting, but never publish stale entries or totals.
        legacy = {r['canonicalEventKey']: r for r in payload['rows']
                  if r.get('bestTier') == 'gold' or (r.get('tiers') or {}).get('gold')
                  or (r.get('qualityComplete') and (payload.get('profile') or [0, 'gold'])[-1] == 'gold')}
        preview = None
        if legacy:
            from .history_repository import HistoryRepository
            visible = [r for r in payload['rows'] if r['canonicalEventKey'] not in legacy]
            summary = _summary(HistoryRepository, payload, legacy, visible, {}, legacy.keys(), True)
            preview = dict(rows=visible, base=dict(payload['base'], summary=summary))
        with _CACHE_LOCK:
            _CACHE = {
                "pendingGold": frozenset(legacy), "preview": preview,
                "checkpointAt": checkpoint_at,
                "overlayAt": payload["generatedAt"] if payload["generatedAt"] != checkpoint_at else None,
                "revisions": payload.get('revisions'),
                "profile": payload.get('profile'),
                "generatedAt": float(payload.get("generatedAt") or 0),
                "base": dict(payload.get("base") or {}),
                "stamps": dict(payload.get("stamps") or {}),
                "fullAt": float(payload.get("fullAt") or 0),
                "rows": [dict(x) for x in payload.get("rows") if isinstance(x, dict)],
                "total": int(payload.get("total") or len(payload.get("rows") or [])),
            }
            _STATE["ready"] = len(_CACHE["rows"]) > len(legacy)
            _STATE["generatedAt"] = _CACHE["generatedAt"]
            _STATE["rows"] = len(_CACHE["rows"]) - len(legacy)
            _STATE["loadMs"] = round((time.perf_counter() - started) * 1000, 1)
        return True
    except Exception:
        return False


def _persist(payload):
    try:
        _SNAPSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = _SNAPSHOT_PATH.with_suffix(".tmp.gz")
        # Encode one game at a time. json.dump over a large nested graph emits
        # millions of tiny writes. json.dumps on the full graph doubles peak RAM.
        with gzip.open(tmp, "wb", compresslevel=1) as fh:
            header = {k: v for k, v in payload.items() if k != "rows"}
            encode = lambda obj: json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str).encode()
            fh.write(encode(header)[:-1] + b',"rows":[')
            for i, row in enumerate(payload["rows"]):
                if i and i % 256 == 0:
                    _beat(_SERVER, "checkpoint", current=str(i))
                if i:
                    fh.write(b",")
                fh.write(encode(row))
            fh.write(b"]}")
        os.replace(tmp, _SNAPSHOT_PATH)
        # Only remove the old overlay after the checkpoint is installed.
        # Its checkpointAt also protects a reader after an interrupted swap.
        _overlay_path().unlink(missing_ok=True)
        return True
    except Exception as exc:
        _STATE["lastError"] = f"persist: {type(exc).__name__}: {exc}"[:300]
        return False


def _audit_page(server, offset, limit=500):
    repo = getattr(server, "HISTORY_REPOSITORY", None)
    if repo is None or not hasattr(repo, "audit_catalog"):
        raise RuntimeError("HISTORY_REPOSITORY.audit_catalog unavailable")
    # The snapshot retains only the first header. Limit the maintenance
    # lock to one page so other background work can progress between pages.
    with repo.background_scan:
        return repo.audit_catalog(
            date_from="", date_to="", league="", best_tier="", status="", search="",
            limit=limit, offset=offset, include_global_summary=(offset == 0),
            current_discovery_version=getattr(server, "HISTORY_DISCOVERY_VERSION", 0),
            quality_target=getattr(server, "HISTORY_QUALITY_TARGET_TIER", "gold"),
        ) or {}


def _beat(server, phase, **fields):
    callback = getattr(server, "_history_worker_beat", None)
    if callback:
        callback("integrity-backend-snapshot", "integrity:" + phase, **fields)


def _build(server):
    if not _BUILD_LOCK.acquire(blocking=False):
        return False
    started = time.perf_counter()
    _STATE.update(building=True, scannedRows=0)
    try:
        repo = server.HISTORY_REPOSITORY
        profile = [getattr(server, "HISTORY_DISCOVERY_VERSION", 0),
                   getattr(server, "HISTORY_QUALITY_TARGET_TIER", "gold")]
        with _CACHE_LOCK:
            old = dict(_CACHE)
        full_at = float(old.get("fullAt") or 0)
        previous = {r['canonicalEventKey']: r for r in old['rows'] if r.get('canonicalEventKey')}
        signatures = old.get('stamps') or {}
        legacy = old.get('pendingGold') or frozenset()
        # Periodic complete replay protects against legacy writers. The first
        # transition from 6.1.26 scans stamps once to establish the change map.
        reuse = bool(signatures and 0 <= time.time() - full_at < 6 * 3600)
        _beat(server, 'checking', current='')
        try:
            revisions = repo.inspector_revisions()
            _STATE['trackingError'] = ''
        except sqlite3.Error as exc:
            revisions = None
            _STATE['trackingError'] = type(exc).__name__
        old_revs = old.get('revisions') or {}
        if old_revs and revisions and (old_revs.get('') != revisions.get('') or
                                      not old_revs.keys() <= revisions.keys()):
            # A restored catalog or interrupted change tracking cannot safely
            # skip rows whose writer did not advance an update timestamp.
            reuse = False
        incremental = bool(reuse and old.get('profile') == profile and revisions and old_revs)
        pending = ([k for k,v in revisions.items() if old_revs.get(k) != v]
                   if incremental else None)
        if incremental and legacy:
            # Unmodified games may predate revision tracking entirely.
            pending.extend(legacy.difference(pending))
        _STATE['scanMode'] = 'changes' if incremental else 'stamps' if reuse else 'full'
        stamps = signatures.copy() if incremental else {}
        records = previous.copy() if incremental else {}
        prior = signatures if reuse and not incremental else {}
        if prior and legacy:
            prior = {k: v for k, v in prior.items() if k not in legacy}
        changed = {}
        cursor, upper = 0, None
        while not _STOP.is_set():
            # All reads are bounded. Never sleep while holding either the
            # maintenance lock or a SQLite transaction.
            busy = _interactive_recent(server)
            limit = 48 if busy else 96
            _beat(server, "materializing", current=str(cursor))
            keys = pending[cursor:cursor+limit] if incremental else None
            acquired = keys != [] and repo.background_scan.acquire(timeout=0.1)
            try:
                next_cursor, upper, batch, refreshed = repo.inspector_batch(
                    cursor, upper, prior, limit=limit, event_keys=keys,
                    current_discovery_version=profile[0], quality_target=profile[1])
            finally:
                if acquired:
                    repo.background_scan.release()
            if incremental:
                for key in set(keys) - batch.keys():
                    stamps.pop(key, None)
                    records.pop(key, None)
                cursor, upper = cursor + len(keys), len(pending)
                _STATE['scannedRows'] = cursor
            else:
                if not stamps.keys().isdisjoint(batch):
                    raise RuntimeError("Duplicate catalog key during snapshot")
                cursor = next_cursor
                _STATE['scannedRows'] += len(batch)
            stamps.update(batch)
            changed.update((r['canonicalEventKey'],r) for r in refreshed)
            for key in batch:
                records[key] = changed[key] if key in changed else previous[key]
            if cursor >= upper:
                break
            _STOP.wait(0.1 if busy or not acquired else 0.004)
        if _STOP.is_set():
            return False
        deleted = previous.keys() - records.keys()
        if changed or deleted or not reuse:
            _beat(server, "summarizing", current=str(len(records)))
            rows = _sorted(records.values())
            summary = _summary(repo, old, previous, rows, changed, deleted, incremental)
            base = {"queryMode": "SQL_PAGE", "summary": summary}
        else:
            rows, base = old['rows'], old['base']
        generated = time.time()
        checkpoint = not reuse or not old.get('checkpointAt') or bool(_STATE['lastError'])
        payload = {"version": VERSION, "generatedAt": generated, "base": base, "rows": rows,
                   "total": len(rows), "stamps": stamps, "fullAt": full_at if reuse else generated,
                   "profile": profile, "revisions": revisions,
                   "checkpointAt": generated if checkpoint else old['checkpointAt']}
        save_start = time.perf_counter()
        overlay_at = old.get('overlayAt')
        if checkpoint:
            _beat(server, "checkpoint", current=str(len(rows)))
            if not _persist(payload):
                return False
            overlay_at = None
        elif changed or deleted or revisions != old.get('revisions') or profile != old.get('profile'):
            _beat(server, "saving", current=str(len(changed)))
            _persist_overlay(payload, changed, deleted, overlay_at)
            overlay_at = generated
        done = time.perf_counter()
        with _CACHE_LOCK:
            _CACHE.update(payload, overlayAt=overlay_at, pendingGold=frozenset(), preview=None)
            _STATE.update(
                ready=True, generatedAt=generated, rows=len(rows), hydratedRows=len(changed),
                reusedRows=len(rows)-len(changed), fullAt=payload['fullAt'],
                buildMs=round((done-started)*1000,1), saveMs=round((done-save_start)*1000,1),
                lastError="",
            )
        _beat(server, "idle", progress=True, current="")
        return True
    except Exception as exc:
        _STATE["lastError"] = f"build: {type(exc).__name__}: {exc}"[:300]
        return False
    finally:
        _STATE["building"] = False
        _BUILD_LOCK.release()


def _norm(v):
    return str(v or "").strip().lower()


def _match_status(row, wanted):
    wanted = _norm(wanted)
    if not wanted:
        return True
    effective = _norm(row.get("effectiveStatus") or row.get("discoveryState") or row.get("status"))
    best = _norm(row.get("bestTier") or "none")
    aliases = {
        "unindexed": ("unindexed", "index_pass_pending", "index pass pending"),
        "searched-empty": ("searched_empty", "source_exhausted_empty", "searched empty"),
        "coverage": ("coverage_complete", "verified_coverage_complete", "coverage complete"),
        "upgrade": ("upgrade_pending", "upgrade_eligible", "verified_upgrade_pending"),
        "partial": ("partial", "verified_partial"),
        "complete": ("quality_complete", "complete"),
        "degraded": ("degraded", "provider_degraded", "degraded_provider"),
        "candidate": ("candidate", "candidate_only"),
        "failed": ("failed", "runtime_failed"),
    }
    if wanted == "no-media":
        return best in ("", "none")
    needles = aliases.get(wanted, (wanted,))
    return any(n in effective for n in needles)


def _filter_rows(rows, qs):
    date_from = str((qs.get("dateFrom") or [""])[-1])[:10]
    date_to = str((qs.get("dateTo") or [""])[-1])[:10]
    league = str((qs.get("league") or [""])[-1]).upper().strip()
    best = _norm((qs.get("bestTier") or [""])[-1])
    status = _norm((qs.get("status") or [""])[-1])
    query = _norm((qs.get("q") or [""])[-1])[:120]

    if not (date_from or date_to or league or best or status or query):
        return rows
    out = []
    for row in rows:
        day = str(row.get("date") or "")[:10]
        if date_from and day < date_from:
            continue
        if date_to and day > date_to:
            continue
        if league and str(row.get("league") or "").upper() != league:
            continue
        row_best = _norm(row.get("bestTier") or "none")
        if best and row_best != best:
            continue
        if status and not _match_status(row, status):
            continue
        if query:
            hay = " ".join(str(row.get(k) or "") for k in ("game", "eventId", "league", "bestTier", "effectiveStatus", "lastError")).lower()
            if query not in hay:
                continue
        out.append(row)
    return out


def _payload(qs):
    with _CACHE_LOCK:
        view = _CACHE.get('preview') or _CACHE
        base = copy.deepcopy(view.get("base") or {})
        rows = list(view.get("rows") or [])
        generated = float(_CACHE.get("generatedAt") or 0)
    try:
        limit = min(500, max(1, int((qs.get("limit") or ["100"])[-1] or 100)))
    except Exception:
        limit = 100
    try:
        offset = max(0, int((qs.get("offset") or ["0"])[-1] or 0))
    except Exception:
        offset = 0
    filtered = _filter_rows(rows, qs)
    page = filtered[offset:offset + limit]
    base.update({
        "ok": True,
        "version": getattr(_SERVER, "APP_VERSION", "5.2.3") if _SERVER else "5.2.3",
        "rows": page,
        "total": len(filtered),
        "limit": limit,
        "offset": offset,
        "materialized": True,
        "snapshotVersion": VERSION,
        "snapshotGeneratedAt": generated,
        "snapshotAgeSeconds": round(max(0, time.time() - generated), 1) if generated else None,
        "snapshotRows": len(rows),
    })
    return base


def _interactive_recent(server, seconds=8.0):
    try:
        state = getattr(server, "CLIENT_ACTIVITY_STATE", {}) or {}
        last = max(float(state.get("lastInteractive") or 0), float(state.get("lastMedia") or 0))
        return bool(last and time.time() - last < float(seconds))
    except Exception:
        return False


def _worker():
    # Loading the compressed report can consume a full CPU and substantial
    # memory. Keep it off the cold start path and reuse fresh reports.
    _SERVER.HISTORY_HTTP_READY.wait()
    getattr(_SERVER, '_lower_background_priority', lambda: None)()
    with _BUILD_LOCK:
        if not _STATE["ready"]:
            _load_disk()
    age = time.time() - float(_STATE.get("generatedAt") or 0)
    delay = max(8.0, 300.0 - age) if _STATE["ready"] and 0 <= age < 300 else 8.0
    if _CACHE.get('pendingGold'):
        delay = 0
    while not _STOP.is_set():
        # The standard worker heartbeat expires in 240s. A normal five-minute
        # refresh interval must not make a healthy idle worker appear stuck.
        while delay > 0:
            if hasattr(_SERVER, "_history_worker_beat") and not _STATE["building"]:
                _SERVER._history_worker_beat("integrity-backend-snapshot", "integrity:idle", current="")
            if _STOP.wait(min(60, delay)):
                return
            delay -= 60
        if _SERVER and not _STOP.is_set():
            _build(_SERVER)
        delay = 60.0 if _STATE["lastError"] else 300.0


def _install_into_server():
    global _SERVER
    deadline = time.time() + 120
    server = None
    while time.time() < deadline:
        candidate = sys.modules.get("__main__")
        if candidate and hasattr(candidate, "Handler") and hasattr(candidate, "send_json") and hasattr(candidate, "HISTORY_REPOSITORY"):
            server = candidate
            break
        time.sleep(0.2)
    if not server:
        return
    _SERVER = server
    try:
        lock=getattr(server,"HISTORY_WORKER_HEALTH_LOCK",None);health=getattr(server,"HISTORY_WORKER_HEALTH",None)
        if lock is not None and isinstance(health,dict):
            with lock:
                health.setdefault("integrity-backend-snapshot",{"heartbeat":time.time(),"phase":"integrity:starting","lastProgress":0.0,"iterations":0,"blocked":0,"current":""})
    except Exception:
        pass
    Handler = server.Handler
    if not getattr(Handler, "__sbbBackendSnapshotV523", False):
        old_get = Handler.do_GET

        def do_GET(self):
            parsed = urlparse(self.path)
            if parsed.path == "/api/history/audit":
                with _CACHE_LOCK:
                    ready = _STATE["ready"]
                if ready:
                    _STATE["served"] += 1
                    return server.send_json(self, _payload(parse_qs(parsed.query)), 200, {
                        "Cache-Control": "no-store",
                        "X-SBB-Backend-Snapshot": VERSION,
                    })
                # Never launch a second full scan on the HTTP thread.
                return server.send_json(self, {"ok": True, "pending": True, "materialized": False,
                    "version": server.APP_VERSION, "rows": [], "total": 0, "summary": {}},
                    202, {"Cache-Control": "no-store", "Retry-After": "5"})
            if parsed.path == "/api/backend-snapshot/status":
                with _CACHE_LOCK:
                    status = copy.deepcopy(_STATE)
                status.update(ok=True, snapshotPath=str(_SNAPSHOT_PATH), requestBuildsDatabase=False)
                return server.send_json(self, status, 200, {"Cache-Control": "no-store"})
            if parsed.path == "/api/backend-snapshot/refresh":
                threading.Thread(target=_build, args=(server,), daemon=True, name="sbb-backend-snapshot-manual-v523").start()
                return server.send_json(self, {"ok": True, "accepted": True, "version": VERSION}, 202)
            return old_get(self)

        Handler.do_GET = do_GET
        Handler.__sbbBackendSnapshotV523 = True

    _STATE["installed"] = True
    threading.Thread(target=_worker, daemon=True, name="sbb-backend-snapshot-v523").start()


def install():
    global _INSTALLED
    with _INSTALL_LOCK:
        if _INSTALLED:
            return False
        _INSTALLED = True
    threading.Thread(target=_install_into_server, daemon=True, name="sbb-backend-snapshot-install-v523").start()
    return True


def diagnostics():
    with _CACHE_LOCK:
        return copy.deepcopy(_STATE)


__all__ = ["VERSION", "install", "diagnostics"]
