"""Sports Big Board v5.2.3 — always-on integrity lane.

Interactive playback and ribbon work never wait for this module.  Conversely,
operator PLAYBACK/SEARCH modes only govern optional discovery; they do not suspend
canonical result correctness, Game Center persistence, or trusted-playlist catch-up.
"""
from __future__ import annotations

import copy
import re
import sys
import threading
import time
from datetime import datetime, timedelta
from urllib.parse import urlparse
try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None

from . import competition_builder as builder
from . import tennis_game_center as tennis_gc

VERSION = "5.2.3-integrity-lane-1"
_INSTALL_LOCK = threading.Lock()
_INSTALLED = False
_SERVER = None
_STOP = threading.Event()
_STATE_LOCK = threading.RLock()
_STATE = {
    "version": VERSION,
    "installed": False,
    "resultHeartbeat": 0.0,
    "playlistHeartbeat": 0.0,
    "gameCenterHeartbeat": 0.0,
    "lastResultRun": 0.0,
    "lastPlaylistKick": 0.0,
    "lastGameCenterWarm": 0.0,
    "resultFinalized": 0,
    "gameCentersWarmed": 0,
    "playlistKicks": 0,
    "unresolvedPastTennis": 0,
    "recentTennisMediaGaps": 0,
    "lastResultError": "",
    "lastPlaylistError": "",
    "lastGameCenterError": "",
    "workModeIndependent": True,
}
_PLAYLIST_LAST_KICK = {}
_GC_LAST_TRY = {}
_RESULT_RETRY = {}  # Only the result worker writes. Keys expire when the event is gone or resolved.
_PLAYLIST_REGISTERED = {}
_MAX_RESULTS = 4
_RESULT_SECONDS = 30


def _clean(v):
    return str(v or "").strip()


def _local_today():
    try:
        tz = getattr(_SERVER, "MEDIA_PREWARM_STATE", {}).get("timezone") if _SERVER else ""
        tz = _clean(tz) or "America/Los_Angeles"
        if ZoneInfo:
            return datetime.now(ZoneInfo(tz)).date()
    except Exception:
        pass
    return datetime.now().date()


def _event_date(event):
    return _clean((event or {}).get("date") or (event or {}).get("gameDate") or (event or {}).get("scheduledAt"))[:10]


def _event_id(event):
    for key in ("eventId", "matchId", "scoreEventId", "espnEventId", "canonicalEventId", "id"):
        v = (event or {}).get(key)
        if v not in (None, ""):
            return str(v)
    return ""


def _team(event, side):
    value = (event or {}).get(f"{side}Team") or (event or {}).get(side) or {}
    return dict(value) if isinstance(value, dict) else {"name": _clean(value), "displayName": _clean(value)}


def _team_name(event, side):
    team = _team(event, side)
    return _clean(team.get("displayName") or team.get("name") or team.get("shortName") or team.get("abbreviation"))


def _status(event):
    raw = (event or {}).get("status")
    if isinstance(raw, dict):
        raw = raw.get("type") or raw.get("name") or raw.get("state") or raw.get("description")
    return _clean(raw).upper()


def _terminal(event):
    s = _status(event)
    return any(x in s for x in ("FINAL", "COMPLETED", "FINISHED", "CANCEL", "POSTPON", "WALKOVER", "WO"))


def _past_unresolved(event, today=None):
    day = _event_date(event)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        return False
    today = today or _local_today()
    try:
        d = datetime.strptime(day, "%Y-%m-%d").date()
    except Exception:
        return False
    return d < today and not _terminal(event)


def _score_value(value):
    try:
        return int(float(value))
    except Exception:
        return "" if value in (None, "") else value


def _competitor_score(comp, other=None):
    raw = (comp or {}).get("score")
    if isinstance(raw, dict):
        raw = raw.get("value") or raw.get("displayValue")
    value = _score_value(raw)
    if value != "":
        return value
    # ESPN tennis linescores are game scores per set. If aggregate sets-won is not
    # present, derive it without guessing from game totals.
    if other is not None:
        left = list((comp or {}).get("linescores") or [])
        right = list((other or {}).get("linescores") or [])
        wins = 0
        for i in range(min(len(left), len(right))):
            a = _score_value((left[i] or {}).get("value") if isinstance(left[i], dict) else left[i])
            b = _score_value((right[i] or {}).get("value") if isinstance(right[i], dict) else right[i])
            if isinstance(a, int) and isinstance(b, int) and a > b:
                wins += 1
        return wins
    return ""


def _espn_completed(match):
    status = (match or {}).get("status") or {}
    stype = status.get("type") if isinstance(status, dict) else {}
    if not isinstance(stype, dict):
        stype = {}
    if stype.get("completed") is True:
        return True
    text = " ".join(_clean(x) for x in (
        stype.get("state"), stype.get("name"), stype.get("description"), stype.get("detail"),
        status.get("type") if isinstance(status, dict) and not isinstance(status.get("type"), dict) else "",
    )).lower()
    return any(token in text for token in ("final", "complete", "finished", "post"))


def _resolved_competitors(event, match):
    espn_away, espn_home = tennis_gc._competitor_map(match)
    a_name, h_name = tennis_gc._match_names(match)
    target_a, target_h = _team_name(event, "away"), _team_name(event, "home")
    direct = tennis_gc._person_similarity(target_a, a_name) + tennis_gc._person_similarity(target_h, h_name)
    reverse = tennis_gc._person_similarity(target_a, h_name) + tennis_gc._person_similarity(target_h, a_name)
    if reverse > direct:
        espn_away, espn_home = espn_home, espn_away
        a_name, h_name = h_name, a_name
        direct = reverse
    if direct < 1.50:
        return None, None
    return espn_away, espn_home


def _apply_final(event, row):
    match = (row or {}).get("match") or {}
    if not _espn_completed(match):
        return None
    away_comp, home_comp = _resolved_competitors(event, match)
    if away_comp is None or home_comp is None:
        return None
    away_score = _competitor_score(away_comp, home_comp)
    home_score = _competitor_score(home_comp, away_comp)
    if away_score == "" or home_score == "":
        return None

    out = copy.deepcopy(event)
    out["status"] = "FINAL"
    out["state"] = "FINAL"
    out["awayScore"] = away_score
    out["homeScore"] = home_score
    out["score"] = {"away": away_score, "home": home_score}
    for side, score in (("away", away_score), ("home", home_score)):
        team = _team(out, side)
        team["score"] = score
        out[side] = team
        out[f"{side}Team"] = team
    out["participants"] = [out.get("awayTeam") or {}, out.get("homeTeam") or {}]
    out["espnMatchId"] = _clean(match.get("id")) or out.get("espnMatchId") or ""
    out["resultAuthority"] = "ESPN_TENNIS_FINALIZER_V523"
    out["resultFinalizedAt"] = time.time()
    out["gameCenterProviderHint"] = "competition-builder"
    return out


def _shell(event):
    return {
        "scoreboard": {
            "away": {"team": _team(event, "away")},
            "home": {"team": _team(event, "home")},
        },
        "event": dict(event or {}),
    }


def _result_beat(server, phase, current="", progress=False):
    # Only actual worker milestones update the heartbeat. A hung provider
    # should still go stale at the normal threshold.
    with _STATE_LOCK:
        _STATE["resultHeartbeat"] = time.time()
    try:
        if hasattr(server, "_history_worker_beat"):
            server._history_worker_beat("integrity-results", "integrity:" + phase,
                                        current=current, progress=progress)
    except Exception as exc:
        with _STATE_LOCK:
            _STATE["lastResultError"] = type(exc).__name__ + ": heartbeat unavailable"


def _pressure_reason(server):
    status = getattr(server, "_history_background_status", lambda: {})()
    if status.get("storagePressure"):
        return "storage-pressure"
    if status.get("resourcePressure"):
        return "resource-pressure"
    if not status.get("canWork", True) or getattr(server, "_media_foreground_busy", lambda: False)():
        return status.get("pauseReason") or "foreground"
    return ""


def _competition_events(comp):
    return (_clean(comp.get("id")).upper(), comp.get("events") or [])


def _due_results(comps, today, now):
    # Do not restart at the first 20 unresolvable matches on each pass.
    # New results get the first look, then the oldest attempted match wins.
    keys = set()
    due = []
    for comp in comps:
        cid, events = _competition_events(comp)
        for ev in events:
            if not _past_unresolved(ev, today):
                continue
            day = _event_date(ev)
            key = (cid, _event_id(ev), day, _team_name(ev, "away"), _team_name(ev, "home"),
                   _clean(ev.get("espnMatchId")))
            if not key[1] or key in keys:
                continue
            keys.add(key)
            misses, last, retry = _RESULT_RETRY.get(key, (0, 0, 0))
            if retry <= now:
                due.append((last, -int(day.replace("-", "")), key, comp, ev, misses))
    for key in _RESULT_RETRY.keys() - keys:
        del _RESULT_RETRY[key]
    due.sort(key=lambda item: item[:2])
    return len(keys), due


def _save_results(server, comp, changes):
    merged = [changes.get(_event_id(ev), ev) for ev in comp["events"]]
    persisted = builder._persist_event_reconciliation(server, comp, merged, changed_only=True)
    if not persisted:
        return 0
    comp.update(persisted)
    try:
        from . import day_state
        engine = getattr(day_state, "_ENGINE", None)
        if engine:
            refresh = getattr(engine, "focus", None) or getattr(engine, "request", None)
            if refresh:
                for day in sorted({_event_date(ev) for ev in changes.values()}):
                    refresh(day)
    except Exception:
        pass
    return len(changes)


def _result_cycle(server):
    started = time.monotonic()
    deadline = started + _RESULT_SECONDS
    budget_expired = False
    _result_beat(server, "checking")
    comps = _tennis_competitions()
    today = _local_today()
    unresolved, due = _due_results(comps, today, started)
    attempts = finalized = warmed = 0
    pressure = _pressure_reason(server)
    pending = {}
    for _, _, key, comp, ev, misses in due:
        # Provider work shares one budget. Always flush resolved scores.
        pressure = pressure or _pressure_reason(server)
        if (_STOP.is_set() or attempts >= (1 if pressure else _MAX_RESULTS)
                or time.monotonic() >= deadline):
            break
        cid, eid, day = key[:3]
        _result_beat(server, "tennis-results", cid + ":" + eid)
        attempts += 1
        fixed = None
        try:
            with tennis_gc.background_lookup(deadline):
                row = tennis_gc._resolve_match(comp, _shell(ev), day, ev)
            fixed = _apply_final(ev, row) if row else None
        except tennis_gc.LookupDeferred:
            # Rotate behind untried games without increasing the miss count.
            now = time.monotonic()
            _RESULT_RETRY[key] = (misses, now, now)
            attempts -= 1
            budget_expired = True
            break
        except Exception as exc:
            with _STATE_LOCK:
                _STATE["lastResultError"] = f"{type(exc).__name__}: {exc}"[:300]
        if fixed:
            pending.setdefault(cid, {})[eid] = fixed
            _RESULT_RETRY.pop(key, None)
        else:
            # Late-posted results retry quickly. Repeated archive misses
            # back off up to six hours, with a new identity eligible immediately.
            now = time.monotonic()
            cap = 1800 if day >= (today - timedelta(days=2)).isoformat() else 21600
            _RESULT_RETRY[key] = (misses + 1, now, now + min(cap, 300 * 2 ** min(misses, 7)))
        _result_beat(server, "checked", cid + ":" + eid, progress=True)
    for comp in comps:
        cid = _clean(comp.get("id")).upper()
        if cid in pending:
            finalized += _save_results(server, comp, pending[cid])
    pressure = pressure or _pressure_reason(server)
    if not _STOP.is_set() and not pressure and not budget_expired and time.monotonic() < deadline:
        try:
            with tennis_gc.background_lookup(deadline):
                warmed = _warm_gc_for_recent_finals(server, comps, today)
        except tennis_gc.LookupDeferred:
            budget_expired = True
    with _STATE_LOCK:
        _STATE.update(lastResultRun=time.time(), resultFinalized=_STATE["resultFinalized"] + finalized,
                      unresolvedPastTennis=max(0, unresolved - finalized), resultAttempts=attempts,
                      resultCoolingDown=unresolved - len(due), resultDeferred=len(due) - attempts,
                      resultBudgetExpired=budget_expired or time.monotonic() >= deadline,
                      resultThrottled=bool(pressure), resultPressureReason=pressure,
                      resultRunSeconds=round(time.monotonic() - started, 2), gameCenterHeartbeat=time.time(),
                      gameCentersWarmed=_STATE["gameCentersWarmed"] + warmed)
        if warmed:
            _STATE["lastGameCenterWarm"] = time.time()
    _result_beat(server, "idle", progress=bool(finalized or warmed))


def _warm_gc_for_recent_finals(server, comps, today):
    candidates = []
    now = time.monotonic()
    eligible = set()
    recent = {(today - timedelta(days=n)).isoformat() for n in range(3)}
    for comp in comps:
        cid, events = _competition_events(comp)
        for ev in events:
            if _event_date(ev) not in recent or not _terminal(ev):
                continue
            key = (cid, _event_id(ev))
            if key[1]:
                eligible.add(key)
                last = _GC_LAST_TRY.get(key, -900)
                if now - last >= 900:
                    candidates.append((last, key, comp, ev))
    for key in _GC_LAST_TRY.keys() - eligible:
        del _GC_LAST_TRY[key]
    candidates.sort(key=lambda item: (item[0], -int(_event_date(item[3]).replace("-", ""))))
    # Bound disk cache reads and attempt at most one network warm per pass.
    for _, key, comp, ev in candidates[:8]:
        _GC_LAST_TRY[key] = now
        with _STATE_LOCK:
            _STATE["gameCenterHeartbeat"] = time.time()
        _result_beat(server, "game-center", ":".join(key))
        try:
            if tennis_gc.peek_tennis_game_center(*key):
                continue
            data = tennis_gc._tennis_game_center(comp, ev)
            if isinstance(data, dict) and (data.get("tennisGameCenter") or {}).get("state") != "MATCH_NOT_RESOLVED":
                tennis_gc._result_put(tennis_gc._route_key(*key), data=data)
                return 1
        except tennis_gc.LookupDeferred:
            _GC_LAST_TRY.pop(key, None)
            raise
        except Exception as exc:
            with _STATE_LOCK:
                _STATE["lastGameCenterError"] = f"{type(exc).__name__}: {exc}"[:300]
        break
    return 0


def _recent_media_gaps(server, comp, days=2):
    repo = getattr(server, "HISTORY_REPOSITORY", None)
    if repo is None or not hasattr(repo, "event_media"):
        return 0
    cid, events = _competition_events(comp)
    today = _local_today()
    by_date = {}
    for ev in events:
        day = _event_date(ev)
        try:
            age = (today - datetime.strptime(day, "%Y-%m-%d").date()).days
        except ValueError:
            continue
        if 0 <= age <= days and _terminal(ev) and _event_id(ev):
            by_date.setdefault(day, []).append(_event_id(ev))
    gaps = 0
    for day, ids in by_date.items():
        # Use the same indexed exact-event query as the ribbon. Propagate DB
        # failures to the worker instead of mistaking an outage for media gaps.
        bulk = getattr(repo, "ribbon_media_for_date", None)
        grouped = bulk(day, leagues=[cid], include_failed=False) if bulk else None
        for eid in ids:
            rows = (grouped.get(repo.canonical_event_key(cid, eid), []) if grouped is not None
                    else repo.event_media(day, cid, eid, include_failed=False))
            if not any(x.get("verifiedPlayable") and (x.get("youtubeId") or x.get("mediaUrl"))
                       for x in rows or [] if isinstance(x, dict)):
                gaps += 1
    return gaps


def _tennis_competitions():
    out = []
    try:
        for comp in builder._load():
            if not comp.get("enabled", True):
                continue
            if _clean(comp.get("sportId")).lower() != "tennis":
                continue
            out.append(dict(comp))
    except Exception:
        pass
    return out


def _result_worker():
    if _STOP.wait(3.0):
        return
    while not _STOP.is_set():
        try:
            _result_cycle(_SERVER)
        except Exception as exc:
            with _STATE_LOCK:
                _STATE["lastResultError"] = f"{type(exc).__name__}: {exc}"[:300]
            _result_beat(_SERVER, "error")
        _STOP.wait(60.0)


def _ensure_playlists(server, comp, gaps):
    # Registration itself can fetch provider metadata, rewrite the store and
    # launch a crawl. Never register twice on the same pass.
    cid = _clean(comp.get("id")).upper()
    sources = comp.get("mediaSources") or {}
    if not any(sources.values()):
        return
    now = time.monotonic()
    state = getattr(server, "OPERATOR_MEDIA_PLAYLIST_CRAWL_STATE", {}) or {}
    if state.get("running"):
        return
    reason = _pressure_reason(server)
    if reason == "storage-pressure":
        return
    interval = 1800 if reason else 900
    force = bool(gaps and now >= _PLAYLIST_LAST_KICK.get(cid, -interval) + interval)
    signature = (comp.get("year"), sources)
    last, prior = _PLAYLIST_REGISTERED.get(cid, (0, None))
    if not force and prior == signature and now - last < 3600:
        return
    scheduled = builder._register_media_sources(server, comp, force_crawl=force)
    _PLAYLIST_REGISTERED[cid] = (now, copy.deepcopy(signature))
    if force:
        _PLAYLIST_LAST_KICK[cid] = now
        if scheduled:
            with _STATE_LOCK:
                _STATE["playlistKicks"] += 1
                _STATE["lastPlaylistKick"] = time.time()
            state["integrityHeartbeat"] = time.time()
            state["integrityLane"] = VERSION


def _playlist_worker():
    """Trusted-playlist integrity lane. It never uses YouTube Search.

    Competition Builder has already normalized the operator playlists.  This worker
    only keeps active/recent tennis playlist ingestion alive even when optional deep
    discovery is in PLAYBACK priority.
    """
    if _STOP.wait(8.0):
        return
    while not _STOP.is_set():
        with _STATE_LOCK:
            _STATE["playlistHeartbeat"] = time.time()
        try:
            if _SERVER and hasattr(_SERVER, "_history_worker_beat"):
                _SERVER._history_worker_beat("integrity-playlists", "integrity:trusted-playlists")
                # v5.2.3 supersedes the old playlist-crawler health ownership.
                # Keep the legacy row explicit rather than reporting a false stale
                # heartbeat after its responsibilities moved into this integrity lane.
                _SERVER._history_worker_beat("playlist-crawler", "superseded:integrity-playlists")
        except Exception:
            pass
        server = _SERVER
        if server:
            total_gaps = 0
            for comp in _tennis_competitions():
                try:
                    gaps = _recent_media_gaps(server, comp, days=2)
                    total_gaps += gaps
                    _ensure_playlists(server, comp, gaps)
                except Exception as exc:
                    with _STATE_LOCK:
                        _STATE["lastPlaylistError"] = f"{type(exc).__name__}: {exc}"[:300]
            with _STATE_LOCK:
                _STATE["recentTennisMediaGaps"] = total_gaps
            try:
                if hasattr(server, "_history_worker_beat"):
                    server._history_worker_beat("integrity-playlists", "integrity:idle", progress=bool(total_gaps==0))
            except Exception:
                pass
        _STOP.wait(90.0)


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
        lock=getattr(server,"HISTORY_WORKER_HEALTH_LOCK",None)
        health=getattr(server,"HISTORY_WORKER_HEALTH",None)
        if lock is not None and isinstance(health,dict):
            with lock:
                for name in ("integrity-results","integrity-playlists"):
                    health.setdefault(name,{"heartbeat":time.time(),"phase":"integrity:starting","lastProgress":0.0,"iterations":0,"blocked":0,"current":""})
    except Exception:
        pass

    Handler = server.Handler
    if not getattr(Handler, "__sbbIntegrityLaneV523", False):
        old_get = Handler.do_GET

        def do_GET(self):
            parsed = urlparse(self.path)
            if parsed.path == "/api/integrity/status":
                with _STATE_LOCK:
                    payload = copy.deepcopy(_STATE)
                payload["ok"] = True
                payload["serverWorkMode"] = str(getattr(server, "_history_work_mode", lambda: "unknown")())
                payload["deepDiscoverySuspended"] = bool(getattr(server, "_history_search_suspended", lambda: False)())
                payload["integritySuspended"] = False
                return server.send_json(self, payload, 200, {"Cache-Control": "no-store"})
            return old_get(self)

        Handler.do_GET = do_GET
        Handler.__sbbIntegrityLaneV523 = True

    with _STATE_LOCK:
        _STATE["installed"] = True
    threading.Thread(target=_result_worker, daemon=True, name="sbb-integrity-results-v523").start()
    threading.Thread(target=_playlist_worker, daemon=True, name="sbb-integrity-playlists-v523").start()


def install():
    global _INSTALLED
    with _INSTALL_LOCK:
        if _INSTALLED:
            return False
        _INSTALLED = True
    threading.Thread(target=_install_into_server, daemon=True, name="sbb-integrity-install-v523").start()
    return True


def diagnostics():
    with _STATE_LOCK:
        return copy.deepcopy(_STATE)


__all__ = ["VERSION", "install", "diagnostics"]
