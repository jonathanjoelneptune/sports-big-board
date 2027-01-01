#!/usr/bin/env python3
"""Sports Big Board v5.5.0 R9 canonical media-health audit service.

The operator page is a control/status console only. Audit queue, browser playback
certification, canonical package selection, and remediation state live on the
Sports Big Board backend VM and persistent SQLite catalog.
"""
from __future__ import annotations

import csv
import io
import json
import os
import queue
import random
import re
import signal
import sqlite3
import threading
import time
import traceback
import unicodedata
from contextlib import closing
from collections import deque
from datetime import datetime, timezone, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlparse, urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from media_repair_liveness import repair_backlog_snapshot
from sbb_load import pressure as repair_pressure
import sbb_browser_space
from sbb.history_repository import HistoryRepository, _whole_video
from sbb.youtube_gateway import YouTubeGateway, YouTubeRateLimited
from sbb.secrets import get_secret
from sbb.catalog_contract import VERIFICATION_VERSION
from sbb.event_matcher import team_name as catalog_team_name

APP_ROOT = Path(__file__).resolve().parent
APP_VERSION = (APP_ROOT / "VERSION").read_text(encoding="utf-8").strip()
AUDIT_GENERATION = "R20-PLAYBACK-EVIDENCE-CORROBORATION"
STATE_DIR = Path(os.environ.get("SBB_STATE_DIR") or (Path.home() / ".sports-big-board")).expanduser()
DB_PATH = STATE_DIR / "cache" / "history.sqlite3"
HOST = os.environ.get("SBB_MEDIA_AUDIT_HOST", "127.0.0.1")
PORT = int(os.environ.get("SBB_MEDIA_AUDIT_PORT", "8091"))
MAIN_API = os.environ.get("SBB_MEDIA_AUDIT_MAIN_API", "http://127.0.0.1:8080").rstrip("/")
PROBE_URL = os.environ.get(
    "SBB_MEDIA_AUDIT_PROBE_URL",
    "https://jonathanjoelneptune.github.io/sports-big-board/media-audit-probe.html",
).strip()
FRESH_SECONDS = int(os.environ.get("SBB_MEDIA_AUDIT_FRESH_SECONDS", str(30 * 86400)))
SOFT_RETRIES = max(1, int(os.environ.get("SBB_MEDIA_AUDIT_SOFT_RETRIES", "2")))
BLUE_FALLBACK_TARGET = max(1, min(5, int(os.environ.get("SBB_MEDIA_AUDIT_BLUE_FALLBACK", "3"))))
DISCOVERY_RETRY_SECONDS = max(5, int(os.environ.get("SBB_MEDIA_AUDIT_DISCOVERY_RETRY_SECONDS", "20")))
DISCOVERY_PASSES = max(1, min(5, int(os.environ.get("SBB_MEDIA_AUDIT_DISCOVERY_PASSES", "3"))))
DISCOVERY_SETTLE_SECONDS = max(0.5, float(os.environ.get("SBB_MEDIA_AUDIT_DISCOVERY_SETTLE_SECONDS", "3")))
DB_BUSY_TIMEOUT_MS = max(1000, min(60000, int(os.environ.get("SBB_MEDIA_AUDIT_DB_BUSY_TIMEOUT_MS", "10000"))))
DB_LOCK_RETRY_SECONDS = max(1.0, float(os.environ.get("SBB_MEDIA_AUDIT_DB_LOCK_RETRY_SECONDS", "3")))
WORKER_EXCEPTION_RETRIES = max(1, min(10, int(os.environ.get("SBB_MEDIA_AUDIT_EXCEPTION_RETRIES", "3"))))
CONTROL_WORKER_JOIN_SECONDS = max(0.5, min(10.0, float(os.environ.get("SBB_MEDIA_AUDIT_CONTROL_JOIN_SECONDS", "2"))))
DISCOVERY_HTTP_TIMEOUT_SECONDS = max(5, min(60, int(os.environ.get("SBB_MEDIA_AUDIT_DISCOVERY_HTTP_TIMEOUT_SECONDS", "20"))))
AUDIT_WORKER_COUNT = max(1, min(4, int(os.environ.get("SBB_MEDIA_AUDIT_WORKERS", "3"))))
DISCOVERY_CONCURRENCY = max(1, min(2, int(os.environ.get("SBB_MEDIA_AUDIT_DISCOVERY_CONCURRENCY", "1"))))
DISCOVERY_SEMAPHORE = threading.Semaphore(DISCOVERY_CONCURRENCY)
DB_WRITE_QUEUE_MAX = max(32, min(4096, int(os.environ.get("SBB_MEDIA_AUDIT_DB_WRITE_QUEUE_MAX", "512"))))
INFRA_RETRIES = max(1, min(4, int(os.environ.get("SBB_MEDIA_AUDIT_INFRA_RETRIES", "2"))))
STATUS_CACHE_REFRESH_SECONDS = max(2.0, min(30.0, float(os.environ.get("SBB_MEDIA_AUDIT_STATUS_CACHE_SECONDS", "5"))))
# R20: certification and repair remain separate engines. The Repair Engine now
# escalates through materially different sources instead of repeating one discovery
# endpoint. Expensive YouTube search.list is last-resort only; official/trusted
# channel uploads are indexed with channels.list + playlistItems.list, whose gateway
# failure domain is independent of search.list quota.
REPAIR_ENABLED = str(os.environ.get("SBB_MEDIA_REPAIR_ENABLED", "1")).lower() in {"1","true","yes","on"}
REPAIR_DISCOVERY_PASSES = max(1, min(2, int(os.environ.get("SBB_MEDIA_REPAIR_DISCOVERY_PASSES", "1"))))
REPAIR_CERT_ATTEMPTS = max(1, min(3, int(os.environ.get("SBB_MEDIA_REPAIR_CERT_ATTEMPTS", "2"))))
REPAIR_CANDIDATE_LIMIT = max(1, min(30, int(os.environ.get("SBB_MEDIA_REPAIR_CANDIDATE_LIMIT", "10"))))
REPAIR_KNOWN_CANDIDATE_LIMIT = max(1, min(10, int(os.environ.get("SBB_MEDIA_REPAIR_KNOWN_CANDIDATE_LIMIT", "3"))))
REPAIR_SALVAGE_CANDIDATE_LIMIT = max(REPAIR_KNOWN_CANDIDATE_LIMIT, min(20, int(os.environ.get("SBB_MEDIA_REPAIR_SALVAGE_LIMIT", "8"))))
REPAIR_SALVAGE_STALE_SECONDS = max(900, int(os.environ.get("SBB_MEDIA_REPAIR_SALVAGE_STALE_SECONDS", str(6 * 3600))))
REPAIR_RECENT_RETRY_SECONDS = max(300, int(os.environ.get("SBB_MEDIA_REPAIR_RECENT_RETRY_SECONDS", str(6 * 3600))))
REPAIR_MIDAGE_RETRY_SECONDS = max(1800, int(os.environ.get("SBB_MEDIA_REPAIR_MIDAGE_RETRY_SECONDS", str(24 * 3600))))
REPAIR_HISTORICAL_RETRY_SECONDS = max(3600, int(os.environ.get("SBB_MEDIA_REPAIR_HISTORICAL_RETRY_SECONDS", str(7 * 24 * 3600))))
REPAIR_LEASE_SECONDS = 1800
REPAIR_DISCOVERY_REUSE_SECONDS = 900


def _repair_delay(event_date, attempts, now):
    """Protect fresh recaps. Back off repeated misses on older events only."""
    try:
        age = (datetime.fromtimestamp(now, AUDIT_TZ).date() -
               datetime.fromisoformat(str(event_date)[:10]).date()).days
    except ValueError:
        age = 999
    if age <= 2:
        return REPAIR_RECENT_RETRY_SECONDS
    base = REPAIR_MIDAGE_RETRY_SECONDS if age <= 7 else REPAIR_HISTORICAL_RETRY_SECONDS
    multiplier = 2 ** min(2, max(0, int(attempts or 0) - 1))
    return min(base * multiplier, max(base, 14 * 86400))


REPAIR_SEED_SECONDS = max(60.0, float(os.environ.get("SBB_MEDIA_REPAIR_SEED_SECONDS", "1800")))
REPAIR_LOCAL_CATALOG_LIMIT = max(50, min(2000, int(os.environ.get("SBB_MEDIA_REPAIR_LOCAL_CATALOG_LIMIT", "500"))))
REPAIR_YOUTUBE_INDEX_ENABLED = str(os.environ.get("SBB_MEDIA_REPAIR_YOUTUBE_INDEX_ENABLED", "1")).lower() in {"1","true","yes","on"}
REPAIR_YOUTUBE_INDEX_REFRESH_SECONDS = max(900, int(os.environ.get("SBB_MEDIA_REPAIR_YOUTUBE_INDEX_REFRESH_SECONDS", str(6 * 3600))))
REPAIR_YOUTUBE_INDEX_CHANNELS = max(5, min(50, int(os.environ.get("SBB_MEDIA_REPAIR_YOUTUBE_INDEX_CHANNELS", "40"))))
REPAIR_YOUTUBE_INDEX_PAGES = max(1, min(4, int(os.environ.get("SBB_MEDIA_REPAIR_YOUTUBE_INDEX_PAGES", "2"))))
REPAIR_YOUTUBE_FALLBACK = str(os.environ.get("SBB_MEDIA_REPAIR_YOUTUBE_FALLBACK", "1")).lower() in {"1","true","yes","on"}
REPAIR_YOUTUBE_QUERY_LIMIT = max(1, min(3, int(os.environ.get("SBB_MEDIA_REPAIR_YOUTUBE_QUERY_LIMIT", "2"))))
REPAIR_YOUTUBE_RESULTS = max(3, min(12, int(os.environ.get("SBB_MEDIA_REPAIR_YOUTUBE_RESULTS", "8"))))
REPAIR_DISCOVERY_SETTLE_SECONDS = max(0.5, float(os.environ.get("SBB_MEDIA_REPAIR_DISCOVERY_SETTLE_SECONDS", str(DISCOVERY_SETTLE_SECONDS))))
PRODUCTION_ENDPOINT_CORE_LEAGUES = {"MLB", "NFL", "NBA", "NHL", "EPL", "MLS", "NCAAF"}
# Recent successful playback is durable evidence. Transient headless/browser
# failures remain audit evidence but cannot revoke/quarantine a recently PLAYED
# asset. Hard failures still revoke immediately.
PLAYABLE_EVIDENCE_FRESH_SECONDS = max(
    3600,
    int(os.environ.get("SBB_MEDIA_AUDIT_PLAYABLE_EVIDENCE_FRESH_SECONDS", str(FRESH_SECONDS)))
)
TRANSIENT_MEDIA_FAILURE_REASONS = {
    "YOUTUBE_START_TIMEOUT", "YOUTUBE_TIME_NOT_ADVANCING", "YOUTUBE_PLAY_CALL_FAILED",
    "YOUTUBE_PLAYER_CREATE_ERROR", "DIRECT_START_TIMEOUT", "DIRECT_TIME_NOT_ADVANCING",
    "DIRECT_PLAY_CALL_FAILED", "YOUTUBE_HTML5_ERROR",
}
HARD_MEDIA_FAILURE_REASONS = {
    "NON_VIDEO_MEDIA_URL", "MEDIA_URL_MISSING", "YOUTUBE_UNAVAILABLE",
    "YOUTUBE_EMBED_DISABLED", "YOUTUBE_INVALID_PARAMETER", "UNKNOWN_MEDIA_KIND",
    "DIRECT_MEDIA_ERROR_4",
}
AUDIT_TIMEZONE = os.environ.get("SBB_MEDIA_AUDIT_TIMEZONE", "America/Los_Angeles").strip() or "America/Los_Angeles"
try:
    AUDIT_TZ = ZoneInfo(AUDIT_TIMEZONE)
except Exception:
    AUDIT_TIMEZONE = "UTC"; AUDIT_TZ = timezone.utc

ASSIGNED = "ASSIGNED"
QUARANTINED = "QUARANTINED"
TERMINAL_QUEUE = {"DONE", "FAILED", "SKIPPED", "DEFERRED"}
INFRA_FAILURES = {
    "BROWSER_WORKER_ERROR", "CHROMEDRIVER_READ_TIMEOUT", "CHROMEDRIVER_CONNECTION_ERROR",
    "SELENIUM_TIMEOUT", "SELENIUM_SESSION_ERROR", "SELENIUM_WEBDRIVER_ERROR",
    "PROBE_PAGE_NOT_READY", "PROBE_EXCEPTION", "YOUTUBE_API_LOAD_ERROR",
    "YOUTUBE_API_LOAD_TIMEOUT", "INVALID_PROBE_RESULT", "EMPTY_PROBE_RESULT",
}
MANAGED_METHODS = {
    "CANONICAL_MEDIA_AUDIT",
    "MEDIA_AUDIT_FAILED",
    "MEDIA_AUDIT_SUPERSEDED",
    "MEDIA_AUDIT_BLUE_SUPPRESSED",
    "MEDIA_AUDIT_NON_CANONICAL",
    "MEDIA_AUDIT_RETAINED_PLAYABLE",
    "MEDIA_AUDIT_FALLBACK_AVAILABLE",
    "MEDIA_AUDIT_ALTERNATE_AVAILABLE",
    "MEDIA_REPAIR_DISCOVERED",
    "MEDIA_REPAIR_CERTIFIED",
    "MEDIA_REPAIR_FAILED",
}
IMAGE_RE = re.compile(r"\.(?:jpe?g|png|webp|gif|svg)(?:$|[?#])", re.I)
YOUTUBE_RE = re.compile(r"(?:youtu\.be/|youtube(?:-nocookie)?\.com/(?:watch\?v=|embed/|shorts/))([A-Za-z0-9_-]{6,20})", re.I)


def _now() -> float:
    return time.time()


def _today() -> str:
    return datetime.now(AUDIT_TZ).date().isoformat()


def _jloads(value, default=None):
    try:
        return json.loads(value or "")
    except Exception:
        return {} if default is None else default


def _jdumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _search_norm(value):
    raw=unicodedata.normalize('NFKD',str(value or '')).encode('ascii','ignore').decode('ascii').lower()
    return re.sub(r'[^a-z0-9]+',' ',raw).strip()


def _iso8601_duration_seconds(value):
    m=re.fullmatch(r'P(?:(?P<d>\d+)D)?T?(?:(?P<h>\d+)H)?(?:(?P<m>\d+)M)?(?:(?P<s>\d+)S)?',str(value or ''))
    if not m: return 0
    return int(m.group('d') or 0)*86400+int(m.group('h') or 0)*3600+int(m.group('m') or 0)*60+int(m.group('s') or 0)


def _is_db_locked(exc) -> bool:
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    msg = str(exc or "").lower()
    return "database is locked" in msg or "database table is locked" in msg or "database is busy" in msg or "sqlite_busy" in msg


def _transient_media_failure_reason(reason: str) -> bool:
    reason = str(reason or "")
    if reason in TRANSIENT_MEDIA_FAILURE_REASONS:
        return True
    return reason.startswith(("REMOTE_", "NETWORK_", "HTTP_5"))


def _hard_media_failure_reason(reason: str) -> bool:
    reason = str(reason or "").upper()
    return reason in HARD_MEDIA_FAILURE_REASONS or reason.startswith("YOUTUBE_ERROR_100")


def _infra_failure_reason(reason: str) -> bool:
    reason = str(reason or "")
    return (
        reason in INFRA_FAILURES
        or reason.startswith("CHROMEDRIVER_")
        or reason.startswith("SELENIUM_")
        or reason.startswith("PROBE_INFRA_")
    )


def _infra_result_from_exception(exc) -> dict:
    name = type(exc).__name__
    message = f"{name}: {exc}"
    lower = message.lower()
    if name == "ReadTimeoutError" or ("localhost" in lower and "read timed out" in lower):
        reason = "CHROMEDRIVER_READ_TIMEOUT"
    elif "sessionnotcreated" in lower or name == "SessionNotCreatedException":
        reason = "SELENIUM_SESSION_ERROR"
    elif "timed out" in lower or name in {"TimeoutException", "TimeoutError"}:
        reason = "SELENIUM_TIMEOUT"
    elif "connection" in lower and ("chromedriver" in lower or "localhost" in lower):
        reason = "CHROMEDRIVER_CONNECTION_ERROR"
    elif "webdriver" in lower or name.endswith("WebDriverException"):
        reason = "SELENIUM_WEBDRIVER_ERROR"
    else:
        reason = "BROWSER_WORKER_ERROR"
    return {"ok": False, "hard": False, "infra": True, "reason": reason, "message": message, "startupMs": 0, "currentTimeDelta": 0}


def _special_event_league(league: str) -> bool:
    return str(league or "").upper() not in PRODUCTION_ENDPOINT_CORE_LEAGUES


def _recent_playable(asset: dict, now=None) -> bool:
    now = _now() if now is None else float(now)
    state = str((asset or {}).get("runtimeState") or "").upper()
    success_at = float((asset or {}).get("runtimeSuccessAt") or 0)
    return bool(
        state == "PLAYED"
        and success_at > 0
        and success_at >= now - PLAYABLE_EVIDENCE_FRESH_SECONDS
    )


def _event_final(event_date: str, final_at: float, event: dict) -> bool:
    if float(final_at or 0) > 0:
        return True
    status = event.get("status")
    status_obj = status if isinstance(status, dict) else {}
    tokens = [
        status if isinstance(status, str) else "",
        status_obj.get("type"), status_obj.get("name"), status_obj.get("state"),
        status_obj.get("description"), status_obj.get("detail"),
        event.get("state"), event.get("gameStatus"), event.get("statusText"),
    ]
    blob = " ".join(str(x or "") for x in tokens).upper()
    if any(x in blob for x in ("CANCEL", "POSTPON", "SUSPEND", "TBD")):
        return False
    if any(x in blob for x in ("FINAL", "COMPLETED", "COMPLETE", "ENDED", "FINISHED", "FT", "AET")):
        return True
    return str(event_date or "") < _today()


def _scheduled_key(event_date: str, event: dict) -> str:
    value=None
    for key in ("scheduledAt", "startTime", "startDate", "dateTime", "datetime", "timestamp", "gameDate"):
        if event.get(key) not in (None, ""):
            value=event.get(key); break
    if value in (None, ""):
        status = event.get("status") if isinstance(event.get("status"), dict) else {}
        for key in ("scheduledAt", "startTime"):
            if status.get(key) not in (None, ""):
                value=status.get(key); break
    try:
        if isinstance(value,(int,float)) or (isinstance(value,str) and re.fullmatch(r"\d+(?:\.\d+)?",value.strip())):
            epoch=float(value)
            if epoch>1e12: epoch/=1000.0
            return f"{epoch:020.3f}"
        raw=str(value or f"{event_date}T23:59:59").strip().replace('Z','+00:00')
        dt=datetime.fromisoformat(raw)
        if dt.tzinfo is None: dt=dt.replace(tzinfo=timezone.utc)
        return f"{dt.timestamp():020.3f}"
    except Exception:
        return f"{event_date.replace('-','')}999999999999"


def _team_name(event: dict, side: str) -> str:
    try:
        name=str(catalog_team_name(event,side) or '')
        if name: return name
    except Exception:
        pass
    raw = event.get(side)
    if isinstance(raw, dict):
        return str(raw.get("displayName") or raw.get("name") or raw.get("shortName") or raw.get("abbreviation") or "")
    competitors = event.get("competitors") or []
    if isinstance(competitors, list):
        for comp in competitors:
            if not isinstance(comp, dict):
                continue
            home_away = str(comp.get("homeAway") or comp.get("side") or "").lower()
            if home_away == side.lower():
                team = comp.get("team") if isinstance(comp.get("team"), dict) else comp
                return str(team.get("displayName") or team.get("name") or team.get("shortDisplayName") or team.get("abbreviation") or "")
    return ""


def _asset_url(item: dict, canonical_url: str = "") -> str:
    for key in ("mediaUrl", "videoUrl", "videoURL", "streamUrl", "playbackUrl", "url", "href", "externalUrl"):
        value = item.get(key)
        if value:
            return str(value)
    return str(canonical_url or "")


def _youtube_id(item: dict, url: str) -> str:
    for key in ("youtubeId", "youtubeID", "videoId", "videoID"):
        value = item.get(key)
        if value:
            return str(value)
    match = YOUTUBE_RE.search(str(url or ""))
    return match.group(1) if match else ""


def _tier(item: dict) -> str:
    value = str(item.get("recapTier") or item.get("tier") or "blue").lower()
    if value == "purple":
        value = "extended"
    if value == "gold":
        return _whole_video(dict(item, recapTier="gold"))["recapTier"]
    return value if value in {"green", "extended", "blue"} else "blue"


class AuditStore:
    AUDIT_SCHEMA_TABLES = {
        "history_media_audit_run",
        "history_media_audit_queue",
        "history_media_audit_asset_result",
        "history_media_canonical_package",
    }

    def __init__(self, db_path: Path):
        self.db_path = str(db_path)
        self.lock = threading.RLock()
        self._repair_initialized = False
        # Do not instantiate HistoryRepository here. Its constructor performs
        # catalog schema/meta writes, which are owned by the main Big Board
        # backend and can collide with that process during audit-service restart.
        # The audit service only needs HistoryRepository.asset_key_for(), which
        # is a static helper and does not require a repository instance.
        self._ensure_schema()

    def connect(self, timeout=None):
        wait_ms = DB_BUSY_TIMEOUT_MS if timeout is None else max(1000, int(float(timeout) * 1000))
        conn = sqlite3.connect(self.db_path, timeout=wait_ms / 1000.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(f"PRAGMA busy_timeout={wait_ms}")
        return conn

    def _schema_ready(self):
        # Read-first startup: an established R9+ catalog already has these tables,
        # so a normal deploy/restart performs no SQLite write at service startup.
        with closing(self.connect(timeout=5)) as conn:
            placeholders=",".join("?" for _ in self.AUDIT_SCHEMA_TABLES)
            rows=conn.execute(
                f"SELECT name FROM sqlite_master WHERE type='table' AND name IN ({placeholders})",
                tuple(sorted(self.AUDIT_SCHEMA_TABLES)),
            ).fetchall()
        return {str(r[0]) for r in rows} == self.AUDIT_SCHEMA_TABLES

    def _ensure_schema(self):
        # Fresh installs still need the audit tables. Retry only that audit-owned
        # schema creation when the main backend temporarily owns SQLite's writer.
        deadline=time.time()+120.0
        while True:
            try:
                if self._schema_ready():
                    return
                self._init_schema()
                return
            except sqlite3.OperationalError as exc:
                if not _is_db_locked(exc) or time.time() >= deadline:
                    raise
                print(
                    f"[media-audit] SQLite busy during audit schema startup; retrying in {DB_LOCK_RETRY_SECONDS:g}s: {exc}",
                    flush=True,
                )
                time.sleep(DB_LOCK_RETRY_SECONDS)

    def _init_schema(self):
        with self.lock, closing(self.connect()) as conn:
            conn.executescript("""
            CREATE TABLE IF NOT EXISTS history_media_audit_run (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              mode TEXT NOT NULL DEFAULT 'ALL', state TEXT NOT NULL DEFAULT 'IDLE',
              start_date TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL DEFAULT 0,
              updated_at REAL NOT NULL DEFAULT 0, completed_at REAL NOT NULL DEFAULT 0,
              total_games INTEGER NOT NULL DEFAULT 0, processed_games INTEGER NOT NULL DEFAULT 0,
              current_ordinal INTEGER NOT NULL DEFAULT 0, current_event_key TEXT NOT NULL DEFAULT '',
              current_phase TEXT NOT NULL DEFAULT '', last_error TEXT NOT NULL DEFAULT '',
              worker_id TEXT NOT NULL DEFAULT '', generation TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS history_media_audit_queue (
              run_id INTEGER NOT NULL, ordinal INTEGER NOT NULL, canonical_event_key TEXT NOT NULL,
              event_date TEXT NOT NULL, scheduled_key TEXT NOT NULL DEFAULT '', league TEXT NOT NULL,
              event_id TEXT NOT NULL, game TEXT NOT NULL DEFAULT '', state TEXT NOT NULL DEFAULT 'PENDING',
              phase TEXT NOT NULL DEFAULT '', health TEXT NOT NULL DEFAULT 'UNTESTED',
              note TEXT NOT NULL DEFAULT '', started_at REAL NOT NULL DEFAULT 0, completed_at REAL NOT NULL DEFAULT 0,
              PRIMARY KEY(run_id, ordinal), UNIQUE(run_id, canonical_event_key),
              FOREIGN KEY(run_id) REFERENCES history_media_audit_run(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_media_audit_queue_state ON history_media_audit_queue(run_id,state,ordinal);
            CREATE TABLE IF NOT EXISTS history_media_audit_asset_result (
              id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER NOT NULL, canonical_event_key TEXT NOT NULL,
              asset_key TEXT NOT NULL, tier TEXT NOT NULL, attempt INTEGER NOT NULL DEFAULT 1,
              state TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '', startup_ms REAL NOT NULL DEFAULT 0,
              current_time_delta REAL NOT NULL DEFAULT 0, browser TEXT NOT NULL DEFAULT '',
              probe_origin TEXT NOT NULL DEFAULT '', tested_at REAL NOT NULL DEFAULT 0,
              details_json TEXT NOT NULL DEFAULT '{}'
            );
            CREATE INDEX IF NOT EXISTS idx_media_audit_asset_event ON history_media_audit_asset_result(canonical_event_key,tested_at);
            CREATE INDEX IF NOT EXISTS idx_media_audit_asset_asset ON history_media_audit_asset_result(asset_key,tested_at);
            CREATE TABLE IF NOT EXISTS history_media_canonical_package (
              canonical_event_key TEXT PRIMARY KEY, audit_run_id INTEGER NOT NULL DEFAULT 0,
              health TEXT NOT NULL DEFAULT 'UNTESTED', gold_asset_key TEXT NOT NULL DEFAULT '',
              green_asset_key TEXT NOT NULL DEFAULT '', purple_asset_key TEXT NOT NULL DEFAULT '',
              blue_asset_keys_json TEXT NOT NULL DEFAULT '[]', preferred_complete INTEGER NOT NULL DEFAULT 0,
              preferred_playable INTEGER NOT NULL DEFAULT 0, rehydration_state TEXT NOT NULL DEFAULT '',
              rehydration_reason TEXT NOT NULL DEFAULT '', certified_at REAL NOT NULL DEFAULT 0,
              worker_generation TEXT NOT NULL DEFAULT '', details_json TEXT NOT NULL DEFAULT '{}'
            );
            """)
            conn.commit()

    # ---------------------------------------------------------------------
    # R16 persistent Media Repair Engine
    # ---------------------------------------------------------------------
    def _repair_schema_ready_conn(self, conn):
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('history_media_repair_queue','history_media_repair_candidate','history_media_repair_source_attempt','history_media_repair_youtube_index')"
        ).fetchall()
        return {str(r[0]) for r in rows} == {"history_media_repair_queue", "history_media_repair_candidate", "history_media_repair_source_attempt", "history_media_repair_youtube_index"}

    def repair_schema_ready(self):
        try:
            with closing(self.connect(timeout=2)) as conn:
                return self._repair_schema_ready_conn(conn)
        except Exception:
            return False

    def ensure_repair_schema(self):
        """Create repair-owned tables lazily; never make service heartbeat depend on this migration."""
        if self.repair_schema_ready():
            return True
        with self.lock, closing(self.connect(timeout=2)) as conn:
            conn.executescript("""
            CREATE TABLE IF NOT EXISTS history_media_repair_queue (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              canonical_event_key TEXT NOT NULL UNIQUE,
              source_audit_run_id INTEGER NOT NULL DEFAULT 0,
              source_ordinal INTEGER NOT NULL DEFAULT 0,
              league TEXT NOT NULL DEFAULT '', event_id TEXT NOT NULL DEFAULT '',
              event_date TEXT NOT NULL DEFAULT '', game TEXT NOT NULL DEFAULT '',
              health TEXT NOT NULL DEFAULT 'INCONCLUSIVE', target TEXT NOT NULL DEFAULT 'RECERTIFY',
              priority INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'PENDING',
              reason TEXT NOT NULL DEFAULT '', attempt_count INTEGER NOT NULL DEFAULT 0,
              recertify_attempts INTEGER NOT NULL DEFAULT 0, discovery_attempts INTEGER NOT NULL DEFAULT 0,
              next_retry_at REAL NOT NULL DEFAULT 0, created_at REAL NOT NULL DEFAULT 0,
              updated_at REAL NOT NULL DEFAULT 0, completed_at REAL NOT NULL DEFAULT 0,
              before_asset_count INTEGER NOT NULL DEFAULT 0, discovered_asset_count INTEGER NOT NULL DEFAULT 0,
              new_asset_keys_json TEXT NOT NULL DEFAULT '[]', repaired_asset_key TEXT NOT NULL DEFAULT '',
              repaired_tier TEXT NOT NULL DEFAULT '', last_provider TEXT NOT NULL DEFAULT '',
              last_error TEXT NOT NULL DEFAULT '', details_json TEXT NOT NULL DEFAULT '{}'
            );
            CREATE INDEX IF NOT EXISTS idx_media_repair_state
              ON history_media_repair_queue(state,priority DESC,next_retry_at,updated_at);
            CREATE TABLE IF NOT EXISTS history_media_repair_candidate (
              id INTEGER PRIMARY KEY AUTOINCREMENT, repair_id INTEGER NOT NULL,
              canonical_event_key TEXT NOT NULL, asset_key TEXT NOT NULL, tier TEXT NOT NULL DEFAULT 'blue',
              provider TEXT NOT NULL DEFAULT '', state TEXT NOT NULL DEFAULT 'DISCOVERED',
              reason TEXT NOT NULL DEFAULT '', discovered_at REAL NOT NULL DEFAULT 0,
              certified_at REAL NOT NULL DEFAULT 0, details_json TEXT NOT NULL DEFAULT '{}',
              UNIQUE(repair_id,asset_key)
            );
            CREATE INDEX IF NOT EXISTS idx_media_repair_candidate_event
              ON history_media_repair_candidate(canonical_event_key,state,discovered_at);
            CREATE TABLE IF NOT EXISTS history_media_repair_source_attempt (
              id INTEGER PRIMARY KEY AUTOINCREMENT, repair_id INTEGER NOT NULL,
              canonical_event_key TEXT NOT NULL, stage TEXT NOT NULL DEFAULT '',
              provider TEXT NOT NULL DEFAULT '', query TEXT NOT NULL DEFAULT '',
              result_count INTEGER NOT NULL DEFAULT 0, new_count INTEGER NOT NULL DEFAULT 0,
              duplicate_count INTEGER NOT NULL DEFAULT 0, rejected_count INTEGER NOT NULL DEFAULT 0,
              quota_blocked INTEGER NOT NULL DEFAULT 0, retry_at REAL NOT NULL DEFAULT 0,
              attempted_at REAL NOT NULL DEFAULT 0, details_json TEXT NOT NULL DEFAULT '{}'
            );
            CREATE INDEX IF NOT EXISTS idx_media_repair_source_attempt_event
              ON history_media_repair_source_attempt(canonical_event_key,attempted_at);
            CREATE TABLE IF NOT EXISTS history_media_repair_youtube_index (
              video_id TEXT PRIMARY KEY, channel_id TEXT NOT NULL DEFAULT '', channel_name TEXT NOT NULL DEFAULT '',
              title TEXT NOT NULL DEFAULT '', description TEXT NOT NULL DEFAULT '', published_at TEXT NOT NULL DEFAULT '',
              playlist_id TEXT NOT NULL DEFAULT '', indexed_at REAL NOT NULL DEFAULT 0,
              details_json TEXT NOT NULL DEFAULT '{}'
            );
            CREATE INDEX IF NOT EXISTS idx_media_repair_youtube_index_published
              ON history_media_repair_youtube_index(published_at,channel_id);
            """)
            conn.commit()
        return True

    @staticmethod
    def _repair_priority(health):
        return {"NO_MEDIA":100, "UNPLAYABLE":90, "DEGRADED":70, "INCONCLUSIVE":40}.get(str(health or '').upper(), 0)

    @staticmethod
    def _repair_target(health):
        return {"DEGRADED":"PREFERRED", "UNPLAYABLE":"ANY", "NO_MEDIA":"ANY", "INCONCLUSIVE":"RECERTIFY"}.get(str(health or '').upper(), "")

    def _sync_repair_job_conn(self, conn, run_id, ordinal, health, note, now=None):
        """Keep one repair job per event synchronized without destroying cooldown state."""
        if not self._repair_schema_ready_conn(conn):
            return False
        now = _now() if now is None else now
        row = conn.execute(
            "SELECT canonical_event_key,league,event_id,event_date,game FROM history_media_audit_queue WHERE run_id=? AND ordinal=?",
            (run_id, ordinal),
        ).fetchone()
        if not row:
            return False
        health = str(health or 'INCONCLUSIVE').upper()
        key = str(row['canonical_event_key'])
        if health == 'HEALTHY':
            conn.execute(
                "UPDATE history_media_repair_queue SET health='HEALTHY',state='CLOSED_HEALTHY',reason=?,updated_at=?,completed_at=?,next_retry_at=0,last_error='' WHERE canonical_event_key=?",
                (str(note or 'Audit confirmed healthy canonical package')[:1000], now, now, key),
            )
            return True
        priority = self._repair_priority(health)
        target = self._repair_target(health)
        if not priority:
            return False
        existing = conn.execute(
            "SELECT id,health,target,priority,state,next_retry_at FROM history_media_repair_queue WHERE canonical_event_key=?",
            (key,),
        ).fetchone()
        if not existing:
            conn.execute(
                """INSERT INTO history_media_repair_queue(
                       canonical_event_key,source_audit_run_id,source_ordinal,league,event_id,event_date,game,
                       health,target,priority,state,reason,next_retry_at,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (key, int(run_id or 0), int(ordinal or 0), str(row['league'] or ''), str(row['event_id'] or ''),
                 str(row['event_date'] or ''), str(row['game'] or ''), health, target, priority, 'PENDING',
                 str(note or health)[:1000], 0, now, now),
            )
            return True

        old_state=str(existing['state'] or '')
        old_health=str(existing['health'] or '').upper()
        old_target=str(existing['target'] or '').upper()
        old_priority=int(existing['priority'] or 0)
        old_retry=float(existing['next_retry_at'] or 0)
        in_progress=old_state in {'SEARCHING','CERTIFYING'}
        health_worsened=priority>old_priority
        target_broadened=(old_target=='RECERTIFY' and target in {'ANY','PREFERRED'}) or (old_target=='PREFERRED' and target=='ANY')
        preserve_cooldown=(old_state=='WAITING_RETRY' and old_retry>now and not health_worsened and not target_broadened)
        if in_progress:
            new_state=old_state; next_retry=old_retry
        elif preserve_cooldown:
            new_state='WAITING_RETRY'; next_retry=old_retry
        else:
            new_state='PENDING'; next_retry=0
        conn.execute(
            """UPDATE history_media_repair_queue SET source_audit_run_id=?,source_ordinal=?,league=?,event_id=?,event_date=?,game=?,
                   health=?,target=?,priority=?,state=?,reason=?,next_retry_at=?,completed_at=0,updated_at=?,
                   last_error=CASE WHEN ?='WAITING_RETRY' THEN last_error ELSE '' END
               WHERE id=?""",
            (int(run_id or 0),int(ordinal or 0),str(row['league'] or ''),str(row['event_id'] or ''),str(row['event_date'] or ''),str(row['game'] or ''),
             health,target,priority,new_state,str(note or health)[:1000],next_retry,now,new_state,int(existing['id'])),
        )
        return True

    def seed_repair_queue(self):
        """Backfill/synchronize repair work from the latest deterministic audit run."""
        if not self.ensure_repair_schema():
            return {"seeded":0}
        now = _now(); seeded = 0; recovered_active = 0; restored = 0
        with self.lock, closing(self.connect(timeout=2)) as conn:
            # Older seeders mistook the salvage strategy for an outdated worker
            # and cancelled its cooldown every five minutes. Reconstruct only
            # proven empty searches, from the attempt time, never from restart.
            if not self._repair_initialized:
                legacy = 'R20 playback-evidence corroboration strategy upgrade: immediate one-time retry'
                rows = conn.execute("""
                    SELECT q.id, q.event_date, a.attempted_at, a.retry_at
                    FROM history_media_repair_queue q
                    JOIN history_media_repair_source_attempt a ON a.id=(
                        SELECT id FROM history_media_repair_source_attempt
                        WHERE canonical_event_key=q.canonical_event_key
                        ORDER BY attempted_at DESC LIMIT 1)
                    WHERE q.state='PENDING' AND q.reason=? AND q.next_retry_at=0
                      AND q.details_json LIKE '%R21_KNOWN_CANDIDATE_SALVAGE%'
                      AND a.repair_id=q.id AND a.stage='GENERIC_YOUTUBE_SEARCH'
                      AND a.new_count=0 AND a.attempted_at BETWEEN ? AND ?
                """, (legacy, now - REPAIR_HISTORICAL_RETRY_SECONDS, now)).fetchall()
                retries = []
                for row in rows:
                    started = row['attempted_at']
                    retry = max(row['retry_at'], started + _repair_delay(row['event_date'], 1, started))
                    if retry > now:
                        retries.append((retry, now, row['id'], legacy))
                if retries:
                    restored = conn.executemany("""
                        UPDATE history_media_repair_queue SET state='WAITING_RETRY',
                            next_retry_at=?, updated_at=?, reason='Restored interrupted search cooldown'
                        WHERE id=? AND state='PENDING' AND reason=? AND next_retry_at=0
                    """, retries).rowcount
                conn.commit()
                self._repair_initialized = True
            # Another worker can be certifying a game while we reconcile.
            # Recover interrupted jobs only after their shared lease expires.
            cur=conn.execute(
                """UPDATE history_media_repair_queue SET state='PENDING',next_retry_at=0,updated_at=?,
                    reason=CASE WHEN reason='' THEN 'Recovered interrupted Repair Engine job' ELSE reason END
                    WHERE state IN ('SEARCHING','CERTIFYING') AND NOT EXISTS (
                        SELECT 1 FROM history_catalog_event e
                        WHERE e.canonical_event_key=history_media_repair_queue.canonical_event_key
                          AND e.claim_owner LIKE 'media-repair:%' AND e.claim_expires_at>?)""",
                (now,now),
            ); recovered_active=int(cur.rowcount or 0)
            # R20_PLAYBACK_EVIDENCE_CORROBORATION migrations are complete.
            # A new audit finding or a new team source can still wake retries.
            latest = conn.execute("SELECT id FROM history_media_audit_run ORDER BY id DESC LIMIT 1").fetchone()
            if not latest:
                conn.commit(); return {"seeded":0,"recoveredActive":recovered_active,"strategyRequeued":0,"cooldownsRestored":restored}
            rows = conn.execute(
                """SELECT ordinal,health,note FROM history_media_audit_queue q
                   WHERE run_id=? AND state IN ('DONE','FAILED','SKIPPED','DEFERRED')
                     AND NOT EXISTS (SELECT 1 FROM history_media_repair_queue r
                         WHERE r.canonical_event_key=q.canonical_event_key
                           AND r.source_audit_run_id=q.run_id AND r.source_ordinal=q.ordinal
                           AND r.updated_at>=q.completed_at)
                     AND (health IN ('DEGRADED','UNPLAYABLE','NO_MEDIA','INCONCLUSIVE')
                          OR EXISTS (SELECT 1 FROM history_media_repair_queue r WHERE r.canonical_event_key=q.canonical_event_key AND r.state NOT IN ('CLOSED_HEALTHY','REPAIRED')))
                   ORDER BY ordinal""",
                (int(latest['id']),),
            ).fetchall()
            for row in rows:
                if self._sync_repair_job_conn(conn, int(latest['id']), int(row['ordinal']), str(row['health'] or ''), str(row['note'] or ''), now):
                    seeded += 1
            conn.commit()
        return {"seeded":seeded,"runId":int(latest['id']),"recoveredActive":recovered_active,"strategyRequeued":0,"cooldownsRestored":restored}

    def repair_liveness(self):
        if not self.repair_schema_ready():
            return {"schemaReady":False,"queue":0,"allRows":0,"states":{},"eligibleNow":0,"coolingDown":0,"running":0,
                    "blocked":0,"nextEligibleAt":0,"nextEligibleInSeconds":0,"availabilityState":"EMPTY","waitReason":"Repair schema unavailable"}
        with closing(self.connect(timeout=2)) as conn:
            return {"schemaReady":True, **repair_backlog_snapshot(conn, now=_now())}

    def repair_summary(self):
        if not self.repair_schema_ready():
            return {"schemaReady":False,"queue":0,"allRows":0,"repaired":0,"states":{},"health":{},"eligibleNow":0,
                    "coolingDown":0,"running":0,"blocked":0,"nextEligibleAt":0,"nextEligibleInSeconds":0,
                    "availabilityState":"EMPTY","waitReason":"Repair schema unavailable"}
        with closing(self.connect(timeout=2)) as conn:
            liveness=repair_backlog_snapshot(conn,now=_now())
            health={str(r["health"]):int(r["n"]) for r in conn.execute("SELECT health,COUNT(*) n FROM history_media_repair_queue GROUP BY health").fetchall()}
            repaired=int(conn.execute("SELECT COUNT(*) FROM history_media_repair_queue WHERE repaired_asset_key<>''").fetchone()[0] or 0)
        return {"schemaReady":True, **liveness, "repaired":repaired, "health":health}

    def repair_queue(self, limit=100, offset=0, state=''):
        if not self.repair_schema_ready():
            return {"rows":[],"total":0,"limit":int(limit or 100),"offset":int(offset or 0),"schemaReady":False}
        limit=max(1,min(500,int(limit or 100))); offset=max(0,int(offset or 0)); state=str(state or '').upper()
        where=""; params=[]
        if state:
            where=" WHERE state=?"; params=[state]
        with closing(self.connect(timeout=2)) as conn:
            total=int(conn.execute("SELECT COUNT(*) FROM history_media_repair_queue"+where,tuple(params)).fetchone()[0] or 0)
            rows=[dict(r) for r in conn.execute(
                "SELECT * FROM history_media_repair_queue"+where+" ORDER BY CASE state WHEN 'SEARCHING' THEN 0 WHEN 'CERTIFYING' THEN 1 WHEN 'PENDING' THEN 2 WHEN 'WAITING_RETRY' THEN 3 ELSE 4 END, priority DESC, next_retry_at, updated_at LIMIT ? OFFSET ?",
                tuple(params+[limit,offset]),
            ).fetchall()]
        return {"rows":rows,"total":total,"limit":limit,"offset":offset,"schemaReady":True}

    def claim_repair_job(self):
        pressure = repair_pressure(STATE_DIR)
        if pressure and pressure != 'media-playback':
            return None
        if not self.ensure_repair_schema():
            return None
        now=_now()
        recent = (datetime.fromtimestamp(now, AUDIT_TZ).date() - timedelta(days=2)).isoformat()
        with self.lock, closing(self.connect(timeout=2)) as conn:
            row=conn.execute(
                """SELECT id,canonical_event_key FROM history_media_repair_queue
                   WHERE state IN ('PENDING','WAITING_RETRY') AND next_retry_at<=?
                     AND (?=0 OR (event_date>=? AND health IN ('NO_MEDIA','UNPLAYABLE')))
                     AND canonical_event_key NOT IN (
                         SELECT canonical_event_key FROM history_catalog_event
                         WHERE claim_expires_at>? AND claim_owner<>'' AND canonical_event_key IS NOT NULL)
                   ORDER BY (event_date>=? AND health IN ('NO_MEDIA','UNPLAYABLE')) DESC,
                            priority DESC, event_date DESC, updated_at ASC LIMIT 1""",
                (now, int(pressure == 'media-playback'), recent, now, recent),
            ).fetchone()
            if not row:
                return None
            # The main discovery service uses this same conditional lease.
            # Both writes commit together. No DB lock is held during discovery.
            owner = f"media-repair:{row['id']}:{os.urandom(16).hex()}"
            key = row['canonical_event_key']
            claimed = conn.execute("""
                UPDATE history_catalog_event SET claim_owner=?,claim_started_at=?,claim_expires_at=?
                WHERE canonical_event_key=? AND (claim_expires_at<=? OR claim_owner='')
            """, (owner, now, now+REPAIR_LEASE_SECONDS, key, now))
            if not claimed.rowcount:
                # A removed event must not starve the rest of the queue.
                conn.execute("""UPDATE history_media_repair_queue SET state='WAITING_RETRY',
                    next_retry_at=?,updated_at=?,last_error='EVENT_NOT_FOUND'
                    WHERE id=? AND state IN ('PENDING','WAITING_RETRY')
                      AND NOT EXISTS (SELECT 1 FROM history_catalog_event WHERE canonical_event_key=?)""",
                    (now + REPAIR_MIDAGE_RETRY_SECONDS, now, row['id'], key))
                conn.commit()
                return None
            taken = conn.execute(
                """UPDATE history_media_repair_queue SET state='SEARCHING',attempt_count=attempt_count+1,
                   updated_at=?,last_error='' WHERE id=? AND state IN ('PENDING','WAITING_RETRY') AND next_retry_at<=?""",
                (now, row['id'], now))
            if not taken.rowcount:
                conn.rollback(); return None
            row=conn.execute("""SELECT q.*,e.last_discovery_at FROM history_media_repair_queue q
                                JOIN history_catalog_event e USING(canonical_event_key)
                                WHERE q.id=?""", (row['id'],)).fetchone()
            conn.commit()
            return dict(row, lease_owner=owner)

    def renew_repair_claim(self, job):
        now = _now()
        with self.lock, closing(self.connect(timeout=2)) as conn, conn:
            renewed = conn.execute("""UPDATE history_catalog_event SET claim_expires_at=?
                    WHERE canonical_event_key=? AND claim_owner=? AND claim_expires_at>?""",
                    (now+REPAIR_LEASE_SECONDS, job['canonical_event_key'], job['lease_owner'], now))
            return bool(renewed.rowcount)

    def release_repair_claim(self, job):
        with self.lock, closing(self.connect(timeout=2)) as conn:
            released=conn.execute("""UPDATE history_catalog_event SET claim_owner='',claim_started_at=0,claim_expires_at=0
                WHERE canonical_event_key=? AND claim_owner=?""", (job['canonical_event_key'],job['lease_owner']))
            if released.rowcount:
                # Only unfinished jobs (e.g. an exception) need recovery here.
                now=_now()
                conn.execute("""UPDATE history_media_repair_queue SET state='WAITING_RETRY',
                    updated_at=?,next_retry_at=?,last_error='REPAIR_INTERRUPTED'
                    WHERE id=? AND state IN ('SEARCHING','CERTIFYING')""", (now, now+300, job['id']))
            conn.commit()
            return bool(released.rowcount)

    def update_repair_job(self, repair_id, *, state=None, health=None, target=None, priority=None, reason=None,
                          next_retry_at=None, last_error=None, discovery_increment=0,
                          recertify_increment=0, before_asset_count=None, discovered_asset_count=None,
                          new_asset_keys=None, last_provider=None, details=None, completed=False):
        if not self.repair_schema_ready():
            return None
        now=_now(); fields=["updated_at=?"]; params=[now]
        mapping={"state":state,"health":health,"target":target,"priority":priority,"reason":reason,"next_retry_at":next_retry_at,
                 "last_error":last_error,"before_asset_count":before_asset_count,"discovered_asset_count":discovered_asset_count,
                 "last_provider":last_provider}
        for col,val in mapping.items():
            if val is not None:
                fields.append(f"{col}=?"); params.append(val)
        if discovery_increment:
            fields.append("discovery_attempts=discovery_attempts+?"); params.append(int(discovery_increment))
        if recertify_increment:
            fields.append("recertify_attempts=recertify_attempts+?"); params.append(int(recertify_increment))
        if new_asset_keys is not None:
            fields.append("new_asset_keys_json=?"); params.append(_jdumps(list(new_asset_keys)))
        if details is not None:
            fields.append("details_json=?"); params.append(_jdumps(details))
        if completed:
            fields.append("completed_at=?"); params.append(now)
        params.append(int(repair_id))
        with self.lock, closing(self.connect(timeout=2)) as conn:
            conn.execute("UPDATE history_media_repair_queue SET "+",".join(fields)+" WHERE id=?",tuple(params))
            conn.commit()
            row=conn.execute("SELECT * FROM history_media_repair_queue WHERE id=?",(int(repair_id),)).fetchone()
        return dict(row) if row else None

    def repair_event_context(self, event_key):
        with closing(self.connect(timeout=2)) as conn:
            row=conn.execute("SELECT canonical_event_key,league,event_id,event_date,event_json,final_at FROM history_catalog_event WHERE canonical_event_key=?",(event_key,)).fetchone()
        if not row:
            return None
        event=_jloads(row['event_json'],{})
        return {"canonical_event_key":row['canonical_event_key'],"league":row['league'],"event_id":row['event_id'],"event_date":row['event_date'],
                "event":event,"game":f"{_team_name(event,'away')} @ {_team_name(event,'home')}".strip(' @') or str(row['event_id'])}

    def repair_event_assets(self, event_key):
        """Return every known GAME association, including repair UNVERIFIED and quarantined history."""
        with closing(self.connect(timeout=2)) as conn:
            rows=conn.execute(
                """SELECT em.association_state,em.association_method,em.association_evidence,em.association_confidence,
                          s.asset_key,s.provider,s.provider_media_id,s.canonical_url,s.title,s.duration_seconds,s.validation_state,
                          s.runtime_state,s.runtime_success_at,s.runtime_failure_at,s.runtime_failure_reason,s.asset_json,s.verified_at,s.updated_at
                   FROM history_event_media em JOIN history_source_media s ON s.asset_key=em.asset_key
                   WHERE em.canonical_event_key=? AND s.scope='GAME'
                   ORDER BY s.verified_at DESC,s.updated_at DESC""",(event_key,)).fetchall()
        out=[]
        for row in rows:
            item=_jloads(row['asset_json'],{}); url=_asset_url(item,row['canonical_url'])
            out.append({"assetKey":row['asset_key'],"provider":row['provider'],"providerMediaId":row['provider_media_id'],
                        "title":row['title'],"durationSeconds":float(row['duration_seconds'] or 0),"validationState":row['validation_state'],
                        "runtimeState":row['runtime_state'],"runtimeSuccessAt":float(row['runtime_success_at'] or 0),
                        "runtimeFailureAt":float(row['runtime_failure_at'] or 0),"runtimeFailureReason":row['runtime_failure_reason'] or '',
                        "associationState":row['association_state'],"associationMethod":row['association_method'] or '',
                        "associationConfidence":float(row['association_confidence'] or 0),"url":url,"youtubeId":_youtube_id(item,url),
                        "tier":_tier(item),"item":item})
        return out

    def refresh_repair_known_transport(self, event_key, assets):
        """Persist fresh transport for an already-known source identity only.

        No media is created or newly associated here, and runtime evidence is left
        untouched. A playback probe must still independently certify the refreshed
        transport before canonical promotion.
        """
        now=_now(); updated=0
        with self.lock, closing(self.connect(timeout=2)) as conn:
            for asset in list(assets or []):
                key=str(asset.get('assetKey') or '')
                if not key: continue
                row=conn.execute(
                    "SELECT asset_json,canonical_url,provider,provider_media_id,title,duration_seconds FROM history_source_media WHERE asset_key=?",
                    (key,),
                ).fetchone()
                if not row: continue
                item=_jloads(row['asset_json'],{})
                incoming=asset.get('item') if isinstance(asset.get('item'),dict) else {}
                item.update(incoming)
                url=str(asset.get('url') or _asset_url(item,row['canonical_url']) or '')
                provider=str(asset.get('provider') or row['provider'] or '')
                media_id=str(asset.get('providerMediaId') or row['provider_media_id'] or '')
                title=str(asset.get('title') or row['title'] or '')
                duration=float(asset.get('durationSeconds') or row['duration_seconds'] or 0)
                if url:
                    item['url']=url; item['externalUrl']=url; item['mediaUrl']=url
                youtube_id=str(asset.get('youtubeId') or '')
                if youtube_id: item['youtubeId']=youtube_id
                if provider: item['provider']=provider
                if media_id: item['providerMediaId']=media_id
                if title: item['title']=title
                if duration: item['durationSeconds']=duration
                cur=conn.execute(
                    "UPDATE history_source_media SET provider=?,provider_media_id=?,canonical_url=?,title=?,duration_seconds=?,asset_json=?,last_seen_at=?,updated_at=? WHERE asset_key=?",
                    (provider,media_id,url,title,duration,_jdumps(item),now,now,key),
                )
                updated+=int(cur.rowcount or 0)
            conn.commit()
        return updated

    def record_repair_source_attempt(self, repair_id, event_key, stage, *, provider='', query='', result_count=0,
                                     new_count=0, duplicate_count=0, rejected_count=0,
                                     quota_blocked=False, retry_at=0, details=None):
        now=_now()
        with self.lock, closing(self.connect(timeout=2)) as conn:
            conn.execute(
                """INSERT INTO history_media_repair_source_attempt(
                     repair_id,canonical_event_key,stage,provider,query,result_count,new_count,duplicate_count,rejected_count,
                     quota_blocked,retry_at,attempted_at,details_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (int(repair_id),event_key,str(stage or ''),str(provider or ''),str(query or '')[:1000],int(result_count or 0),
                 int(new_count or 0),int(duplicate_count or 0),int(rejected_count or 0),1 if quota_blocked else 0,
                 float(retry_at or 0),now,_jdumps(details or {})),
            )
            conn.commit()
        return True

    def repair_stage_summary(self, repair_id=0, event_key=''):
        if not self.repair_schema_ready(): return []
        where=[]; params=[]
        if repair_id: where.append('repair_id=?'); params.append(int(repair_id))
        if event_key: where.append('canonical_event_key=?'); params.append(str(event_key))
        sql="SELECT stage,provider,COUNT(*) attempts,SUM(result_count) results,SUM(new_count) new_count,SUM(duplicate_count) duplicates,SUM(rejected_count) rejected,MAX(quota_blocked) quota_blocked,MAX(retry_at) retry_at,MAX(attempted_at) last_at FROM history_media_repair_source_attempt"
        if where: sql+=' WHERE '+' AND '.join(where)
        sql+=' GROUP BY stage,provider ORDER BY last_at DESC'
        with closing(self.connect(timeout=2)) as conn:
            return [dict(r) for r in conn.execute(sql,tuple(params)).fetchall()]

    def repair_catalog_search(self, away_terms, home_terms, event_date, limit=500):
        """Deep-search already-known source media, including media not assigned to this event."""
        away_terms=list(filter(None, map(_search_norm, away_terms)))
        home_terms=list(filter(None, map(_search_norm, home_terms)))
        if not away_terms or not home_terms: return []
        a=min((x for x in away_terms if len(x)>=3),key=len,default=away_terms[0]); h=min((x for x in home_terms if len(x)>=3),key=len,default=home_terms[0])
        with closing(self.connect(timeout=2)) as conn:
            # Terms contain only ASCII letters, digits and spaces. Stock SQLite
            # LIKE already folds ASCII. Avoid LOWER on every archived title
            # while retaining the legacy query on case-sensitive SQLite builds.
            column = 'title' if conn.execute("SELECT 'A' LIKE 'a'").fetchone()[0] else 'LOWER(title)'
            rows=conn.execute(
                f"""SELECT asset_key,provider,provider_media_id,canonical_url,title,duration_seconds,published_at,channel_id,channel_name,
                          validation_state,runtime_state,runtime_success_at,runtime_failure_at,runtime_failure_reason,asset_json,updated_at
                   FROM history_source_media
                   WHERE scope='GAME' AND {column} LIKE ? AND {column} LIKE ?
                   ORDER BY CASE WHEN substr(published_at,1,10)=? THEN 0 ELSE 1 END, updated_at DESC LIMIT ?""",
                ('%'+a+'%','%'+h+'%',str(event_date or '')[:10],int(limit)),
            ).fetchall()
        out=[]
        for row in rows:
            item=_jloads(row['asset_json'],{}); url=_asset_url(item,row['canonical_url'])
            out.append({"assetKey":row['asset_key'],"provider":row['provider'],"providerMediaId":row['provider_media_id'],
                        "title":row['title'],"durationSeconds":float(row['duration_seconds'] or 0),"publishedAt":row['published_at'] or '',
                        "channelId":row['channel_id'] or '',"channelName":row['channel_name'] or '',"validationState":row['validation_state'],
                        "runtimeState":row['runtime_state'],"runtimeSuccessAt":float(row['runtime_success_at'] or 0),
                        "runtimeFailureAt":float(row['runtime_failure_at'] or 0),"runtimeFailureReason":row['runtime_failure_reason'] or '',
                        "associationState":"UNASSIGNED","associationMethod":"R19_LOCAL_CATALOG_SEARCH", "associationConfidence":0.0,
                        "url":url,"youtubeId":_youtube_id(item,url),"tier":_tier(item),"item":item})
        return out

    def associate_existing_repair_candidates(self, repair_id, event_key, assets, source='R20_LOCAL_CATALOG'):
        """Attach already-known source assets as UNVERIFIED candidates for this exact event."""
        now=_now(); keys=[]
        with self.lock, closing(self.connect(timeout=2)) as conn:
            for asset in list(assets or []):
                key=str(asset.get('assetKey') or '')
                if not key: continue
                keys.append(key)
                conn.execute(
                    """INSERT INTO history_event_media(canonical_event_key,asset_key,association_state,association_confidence,association_method,association_evidence,matcher_version,first_associated_at,updated_at)
                       VALUES(?,?,'UNVERIFIED',?,'MEDIA_REPAIR_DISCOVERED',?,?,?,?)
                       ON CONFLICT(canonical_event_key,asset_key) DO UPDATE SET association_state=CASE WHEN history_event_media.association_state='QUARANTINED' THEN history_event_media.association_state ELSE 'UNVERIFIED' END,
                         association_confidence=MAX(history_event_media.association_confidence,excluded.association_confidence),association_method=CASE WHEN history_event_media.association_state='QUARANTINED' THEN history_event_media.association_method ELSE 'MEDIA_REPAIR_DISCOVERED' END,
                         association_evidence=CASE WHEN history_event_media.association_state='QUARANTINED' THEN history_event_media.association_evidence ELSE excluded.association_evidence END,updated_at=excluded.updated_at""",
                    (event_key,key,float(asset.get('repairConfidence') or .92),f"{source}; repair job {int(repair_id)} exact participant/date candidate",0,now,now),
                )
                conn.execute(
                    """INSERT INTO history_media_repair_candidate(repair_id,canonical_event_key,asset_key,tier,provider,state,reason,discovered_at,details_json)
                       VALUES(?,?,?,?,?,'DISCOVERED',?,?,?)
                       ON CONFLICT(repair_id,asset_key) DO UPDATE SET tier=excluded.tier,provider=excluded.provider,state='DISCOVERED',reason=excluded.reason,details_json=excluded.details_json""",
                    (int(repair_id),event_key,key,str(asset.get('tier') or 'blue'),str(asset.get('provider') or ''),source,now,
                     _jdumps({"title":asset.get('title') or '',"url":asset.get('url') or '',"publishedAt":asset.get('publishedAt') or '',"source":source})),
                )
            conn.commit()
        return keys

    def trusted_youtube_channels(self, limit=40):
        """Empirically trusted channels: channels already producing assigned/PLAYED GAME media."""
        with closing(self.connect(timeout=2)) as conn:
            rows=conn.execute(
                """SELECT s.channel_id,MAX(s.channel_name) channel_name,COUNT(DISTINCT s.asset_key) asset_count,
                          SUM(CASE WHEN s.runtime_state='PLAYED' THEN 1 ELSE 0 END) played_count,
                          SUM(CASE WHEN em.association_state='ASSIGNED' THEN 1 ELSE 0 END) assigned_count
                   FROM history_source_media s LEFT JOIN history_event_media em ON em.asset_key=s.asset_key
                   WHERE UPPER(s.provider) LIKE '%YOUTUBE%' AND COALESCE(s.channel_id,'')<>'' AND s.scope='GAME'
                   GROUP BY s.channel_id
                   HAVING SUM(CASE WHEN s.runtime_state='PLAYED' THEN 1 ELSE 0 END)>=2
                       OR SUM(CASE WHEN em.association_state='ASSIGNED' THEN 1 ELSE 0 END)>=5
                   ORDER BY played_count DESC,assigned_count DESC,asset_count DESC LIMIT ?""",
                (int(limit),),
            ).fetchall()
        return [dict(r) for r in rows]

    def repair_youtube_index_last_refresh(self):
        if not self.repair_schema_ready(): return 0.0
        with closing(self.connect(timeout=2)) as conn:
            row=conn.execute("SELECT MAX(indexed_at) t FROM history_media_repair_youtube_index").fetchone()
        return float((row['t'] if row else 0) or 0)

    def upsert_repair_youtube_index(self, videos):
        now=_now(); n=0
        with self.lock, closing(self.connect(timeout=2)) as conn:
            for v in list(videos or []):
                vid=str(v.get('videoId') or '')
                if not vid: continue
                conn.execute(
                    """INSERT INTO history_media_repair_youtube_index(video_id,channel_id,channel_name,title,description,published_at,playlist_id,indexed_at,details_json)
                       VALUES(?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(video_id) DO UPDATE SET channel_id=excluded.channel_id,channel_name=excluded.channel_name,title=excluded.title,
                         description=excluded.description,published_at=excluded.published_at,playlist_id=excluded.playlist_id,indexed_at=excluded.indexed_at,details_json=excluded.details_json""",
                    (vid,str(v.get('channelId') or ''),str(v.get('channelName') or ''),str(v.get('title') or ''),str(v.get('description') or ''),
                     str(v.get('publishedAt') or ''),str(v.get('playlistId') or ''),now,_jdumps(v)),
                ); n+=1
            conn.commit()
        return n

    def repair_youtube_index_candidates(self, start_date, end_date, limit=500):
        if not self.repair_schema_ready(): return []
        with closing(self.connect(timeout=2)) as conn:
            rows=conn.execute(
                """SELECT video_id,title,description,published_at,channel_id,channel_name
                   FROM history_media_repair_youtube_index WHERE published_at>=? AND published_at<=?
                   ORDER BY published_at DESC LIMIT ?""",
                (str(start_date),str(end_date),int(limit)),
            ).fetchall()
        return [dict(r) for r in rows]

    def mark_repair_discovered(self, repair_id, event_key, assets):
        """Newly discovered repair links are hidden from normal playback until certification passes."""
        now=_now(); keys=[]
        with self.lock, closing(self.connect(timeout=2)) as conn:
            for asset in assets:
                key=str(asset.get('assetKey') or '')
                if not key: continue
                keys.append(key)
                conn.execute(
                    "UPDATE history_event_media SET association_state='UNVERIFIED',association_method='MEDIA_REPAIR_DISCOVERED',association_evidence=?,updated_at=? WHERE canonical_event_key=? AND asset_key=?",
                    (f"Repair job {int(repair_id)} discovered candidate; awaiting canonical playback certification",now,event_key,key),
                )
                conn.execute(
                    """INSERT INTO history_media_repair_candidate(repair_id,canonical_event_key,asset_key,tier,provider,state,reason,discovered_at,details_json)
                       VALUES(?,?,?,?,?,'DISCOVERED','',?,?)
                       ON CONFLICT(repair_id,asset_key) DO UPDATE SET tier=excluded.tier,provider=excluded.provider,state='DISCOVERED',reason='',details_json=excluded.details_json""",
                    (int(repair_id),event_key,key,str(asset.get('tier') or 'blue'),str(asset.get('provider') or ''),now,
                     _jdumps({"title":asset.get('title') or '',"url":asset.get('url') or '',"source":"SBB_MULTI_PROVIDER_DISCOVERY"})),
                )
            conn.commit()
        return keys

    def ingest_repair_youtube_candidates(self, repair_id, event_key, candidates):
        """Persist high-confidence direct YouTube repair discoveries as UNVERIFIED GAME media."""
        now=_now(); keys=[]
        with self.lock, closing(self.connect(timeout=2)) as conn:
            for cand in list(candidates or []):
                video_id=str(cand.get('youtubeId') or '')
                if not re.fullmatch(r'[A-Za-z0-9_-]{6,20}',video_id): continue
                key=f"yt:{video_id}"; keys.append(key)
                tier=str(cand.get('tier') or 'blue')
                url=f"https://www.youtube.com/watch?v={video_id}"
                item={"assetKey":key,"provider":"YOUTUBE","providerMediaId":video_id,"youtubeId":video_id,
                      "url":url,"externalUrl":url,"mediaUrl":url,"title":cand.get('title') or '',
                      "durationSeconds":float(cand.get('durationSeconds') or 0),"recapTier":tier,
                      "scope":"GAME","intent":"HIGHLIGHTS","repairDiscovery":True,
                      "repairJobId":int(repair_id),"channelId":cand.get('channelId') or '',"channelName":cand.get('channelName') or ''}
                conn.execute(
                    """INSERT INTO history_source_media(asset_key,provider,provider_media_id,canonical_url,title,duration_seconds,published_at,channel_id,channel_name,
                           scope,intent,catalog_state,validation_state,runtime_state,asset_json,first_seen_at,last_seen_at,updated_at)
                       VALUES(?,?,?,?,?,?,?,?,?,'GAME','HIGHLIGHTS','UNASSIGNED','CANDIDATE','UNKNOWN',?,?,?,?)
                       ON CONFLICT(asset_key) DO UPDATE SET provider=excluded.provider,provider_media_id=excluded.provider_media_id,
                         canonical_url=excluded.canonical_url,title=excluded.title,duration_seconds=excluded.duration_seconds,
                         published_at=excluded.published_at,channel_id=excluded.channel_id,channel_name=excluded.channel_name,
                         asset_json=excluded.asset_json,last_seen_at=excluded.last_seen_at,updated_at=excluded.updated_at""",
                    (key,'YOUTUBE',video_id,url,str(cand.get('title') or ''),float(cand.get('durationSeconds') or 0),str(cand.get('publishedAt') or ''),
                     str(cand.get('channelId') or ''),str(cand.get('channelName') or ''),_jdumps(item),now,now,now),
                )
                conn.execute(
                    """INSERT INTO history_event_media(canonical_event_key,asset_key,association_state,association_confidence,association_method,association_evidence,matcher_version,first_associated_at,updated_at)
                       VALUES(?,?,'UNVERIFIED',?,'MEDIA_REPAIR_DISCOVERED',?,?,?,?)
                       ON CONFLICT(canonical_event_key,asset_key) DO UPDATE SET association_state='UNVERIFIED',association_confidence=MAX(history_event_media.association_confidence,excluded.association_confidence),
                         association_method='MEDIA_REPAIR_DISCOVERED',association_evidence=excluded.association_evidence,updated_at=excluded.updated_at""",
                    (event_key,key,float(cand.get('confidence') or .9),
                     f"Direct YouTube repair fallback matched both participants within event date window; repair job {int(repair_id)}",
                     0,now,now),
                )
                conn.execute(
                    """INSERT INTO history_media_repair_candidate(repair_id,canonical_event_key,asset_key,tier,provider,state,reason,discovered_at,details_json)
                       VALUES(?,?,?,?,?,'DISCOVERED','DIRECT_YOUTUBE_FALLBACK',?,?)
                       ON CONFLICT(repair_id,asset_key) DO UPDATE SET tier=excluded.tier,provider=excluded.provider,state='DISCOVERED',reason=excluded.reason,details_json=excluded.details_json""",
                    (int(repair_id),event_key,key,tier,'YOUTUBE',now,_jdumps(cand)),
                )
            conn.commit()
        return keys

    def record_repair_candidate(self, repair_id, event_key, asset, result):
        now=_now(); reason=str(result.get('reason') or ('PLAYING_TIME_ADVANCED' if result.get('ok') else 'UNKNOWN'))[:500]
        state='PLAYED' if result.get('ok') else ('HARD_FAILED' if result.get('hard') or _hard_media_failure_reason(reason) else ('INFRA_ERROR' if result.get('infra') or _infra_failure_reason(reason) else 'INCONCLUSIVE'))
        with self.lock, closing(self.connect(timeout=2)) as conn:
            conn.execute(
                """INSERT INTO history_media_repair_candidate(repair_id,canonical_event_key,asset_key,tier,provider,state,reason,discovered_at,certified_at,details_json)
                   VALUES(?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(repair_id,asset_key) DO UPDATE SET state=excluded.state,reason=excluded.reason,certified_at=excluded.certified_at,details_json=excluded.details_json""",
                (int(repair_id),event_key,str(asset.get('assetKey') or ''),str(asset.get('tier') or 'blue'),str(asset.get('provider') or ''),state,reason,now,now,
                 _jdumps({"result":result,"title":asset.get('title') or '',"url":asset.get('url') or ''})),
            )
            if state=='HARD_FAILED':
                conn.execute(
                    "UPDATE history_event_media SET association_state='QUARANTINED',association_method='MEDIA_REPAIR_FAILED',association_evidence=?,updated_at=? WHERE canonical_event_key=? AND asset_key=?",
                    (f"Repair certification definitive hard failure: {reason}",now,event_key,str(asset.get('assetKey') or '')),
                )
            conn.commit()
        return state

    def promote_repaired_candidate(self, repair_id, event_key, asset, source_run_id=0, reason=''):
        """Promote a certified repair into the shared event-media database and canonical package."""
        now=_now(); key=str(asset.get('assetKey') or ''); tier=str(asset.get('tier') or 'blue').lower()
        if not key:
            raise ValueError('repair promotion requires assetKey')
        with self.lock, closing(self.connect(timeout=2)) as conn:
            src=conn.execute("SELECT runtime_state,runtime_failure_reason FROM history_source_media WHERE asset_key=?",(key,)).fetchone()
            if not src or str(src['runtime_state'] or '').upper()!='PLAYED':
                raise RuntimeError('repair candidate cannot become canonical before PLAYED certification')
            pkg=conn.execute("SELECT * FROM history_media_canonical_package WHERE canonical_event_key=?",(event_key,)).fetchone()
            data=dict(pkg) if pkg else {}
            # Do not preserve definitively dead canonical pointers.
            def usable(existing_key):
                if not existing_key: return ''
                row=conn.execute("SELECT runtime_state,runtime_failure_reason FROM history_source_media WHERE asset_key=?",(existing_key,)).fetchone()
                if row and str(row['runtime_state'] or '').upper()=='FAILED' and _hard_media_failure_reason(str(row['runtime_failure_reason'] or '')):
                    return ''
                return str(existing_key)
            gold=''  # This package contains whole videos only.
            green=usable(data.get('green_asset_key') or '')
            purple=usable(data.get('purple_asset_key') or '')
            blue=[usable(x) for x in _jloads(data.get('blue_asset_keys_json') or '[]',[]) if usable(x)]
            if tier=='gold': tier=_tier(dict(asset.get('item') or asset, recapTier='gold'))
            if tier=='green': green=key
            elif tier=='extended': purple=key
            else:
                if key not in blue: blue.insert(0,key)
                blue=blue[:BLUE_FALLBACK_TARGET]
            preferred=bool(green or purple)
            health='HEALTHY' if preferred else ('DEGRADED' if (blue or gold) else 'INCONCLUSIVE')
            repair_state='' if health=='HEALTHY' else 'PREFERRED_MEDIA_REQUIRED'
            repair_reason='' if health=='HEALTHY' else 'Repair restored playable fallback; preferred Green/Purple still required'
            evidence=str(reason or 'PLAYING_TIME_ADVANCED')
            conn.execute(
                "UPDATE history_event_media SET association_state='ASSIGNED',association_method='MEDIA_REPAIR_CERTIFIED',association_evidence=?,updated_at=? WHERE canonical_event_key=? AND asset_key=?",
                (f"Repair job {int(repair_id)} promoted playable canonical game media; evidence: {evidence}",now,event_key,key),
            )
            conn.execute(
                """INSERT INTO history_media_canonical_package(canonical_event_key,audit_run_id,health,gold_asset_key,green_asset_key,purple_asset_key,blue_asset_keys_json,preferred_complete,preferred_playable,rehydration_state,rehydration_reason,certified_at,worker_generation,details_json)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(canonical_event_key) DO UPDATE SET audit_run_id=excluded.audit_run_id,health=excluded.health,
                     gold_asset_key=excluded.gold_asset_key,green_asset_key=excluded.green_asset_key,purple_asset_key=excluded.purple_asset_key,
                     blue_asset_keys_json=excluded.blue_asset_keys_json,preferred_complete=excluded.preferred_complete,preferred_playable=excluded.preferred_playable,
                     rehydration_state=excluded.rehydration_state,rehydration_reason=excluded.rehydration_reason,certified_at=excluded.certified_at,
                     worker_generation=excluded.worker_generation,details_json=excluded.details_json""",
                (event_key,int(source_run_id or data.get('audit_run_id') or 0),health,gold,green,purple,_jdumps(blue),1 if green and purple else 0,1 if preferred else 0,
                 repair_state,repair_reason,now,AUDIT_GENERATION,
                 _jdumps({"repairJobId":int(repair_id),"repairedAssetKey":key,"repairedTier":tier,"repairReason":str(reason or ''),
                          "canonicalWriteBack":True,"selections":{"gold":gold,"green":green,"purple":purple,"blue":blue}})),
            )
            latest=conn.execute("SELECT id FROM history_media_audit_run ORDER BY id DESC LIMIT 1").fetchone()
            if latest:
                conn.execute(
                    "UPDATE history_media_audit_queue SET health=?,note=?,phase='COMPLETE' WHERE run_id=? AND canonical_event_key=? AND state IN ('DONE','DEFERRED','FAILED','SKIPPED')",
                    (health,f"Media Repair job {int(repair_id)} promoted certified {tier}: {key}",int(latest['id']),event_key),
                )
            retry_at=0 if health=='HEALTHY' else now + REPAIR_HISTORICAL_RETRY_SECONDS
            conn.execute(
                """UPDATE history_media_repair_queue SET health=?,target=?,priority=?,state=?,reason=?,repaired_asset_key=?,repaired_tier=?,
                       next_retry_at=?,updated_at=?,completed_at=?,last_error='' WHERE id=?""",
                (health,self._repair_target(health),self._repair_priority(health),
                 'REPAIRED' if health=='HEALTHY' else 'WAITING_RETRY',
                 f"Certified repair promoted to shared canonical database: {tier} {key}",key,tier,retry_at,now,now if health=='HEALTHY' else 0,int(repair_id)),
            )
            conn.commit()
        return {"health":health,"assetKey":key,"tier":tier,"green":green,"purple":purple,"blue":blue,"canonical":True}

    def _eligible_events(self, start_date: str):
        start_date = str(start_date or _today())[:10]
        with closing(self.connect()) as conn:
            rows = conn.execute(
                "SELECT canonical_event_key,league,event_id,event_date,event_json,final_at FROM history_catalog_event WHERE event_date<=? ORDER BY event_date DESC,canonical_event_key",
                (start_date,),
            ).fetchall()
        events = []
        for row in rows:
            event = _jloads(row["event_json"], {})
            if not _event_final(row["event_date"], row["final_at"], event):
                continue
            away, home = _team_name(event, "away"), _team_name(event, "home")
            game = f"{away} @ {home}".strip(" @") or str(row["event_id"])
            events.append({
                "canonicalEventKey": row["canonical_event_key"], "league": row["league"],
                "eventId": row["event_id"], "date": row["event_date"], "event": event,
                "scheduledKey": _scheduled_key(row["event_date"], event), "game": game,
            })
        # Frozen deterministic order: newest date first; within each date actual scheduled time.
        events.sort(key=lambda x: (x["date"],), reverse=True)
        ordered = []
        by_date = {}
        for item in events:
            by_date.setdefault(item["date"], []).append(item)
        for date in sorted(by_date.keys(), reverse=True):
            ordered.extend(sorted(by_date[date], key=lambda x: (x["scheduledKey"], x["league"], x["eventId"], x["canonicalEventKey"])))
        return ordered

    def newest_eligible_date(self):
        today=_today()
        with closing(self.connect()) as conn:
            row=conn.execute("SELECT MAX(event_date) d FROM history_catalog_event WHERE event_date<=? AND (final_at>0 OR event_date<?)",(today,today)).fetchone()
        return str((row["d"] if row else "") or "")

    def active_run(self):
        with closing(self.connect()) as conn:
            row = conn.execute("SELECT * FROM history_media_audit_run ORDER BY id DESC LIMIT 1").fetchone()
        return dict(row) if row else None

    def exact_run_state(self, run_id: int):
        with closing(self.connect()) as conn:
            row = conn.execute("SELECT state FROM history_media_audit_run WHERE id=?", (int(run_id),)).fetchone()
        return str(row["state"] or "") if row else ""

    def start_run(self, mode="ALL", start_date=""):
        mode = str(mode or "ALL").upper()
        if mode not in {"ALL", "FAILED", "STALE"}:
            mode = "ALL"
        start_date = str(start_date or self.newest_eligible_date() or _today())[:10]
        events = self._eligible_events(start_date)
        now = _now()
        with self.lock, closing(self.connect()) as conn:
            conn.execute("UPDATE history_media_audit_run SET state='STOPPED',updated_at=? WHERE state IN ('RUNNING','PAUSED')", (now,))
            cur = conn.execute(
                "INSERT INTO history_media_audit_run(mode,state,start_date,created_at,updated_at,total_games,worker_id,generation) VALUES(?,?,?,?,?,?,?,?)",
                (mode, "RUNNING", start_date, now, now, 0, f"canonical-audit-{os.getpid()}", AUDIT_GENERATION),
            )
            run_id = int(cur.lastrowid)
            ordinal = 0
            for event in events:
                if mode != "ALL":
                    pkg = conn.execute("SELECT health,certified_at FROM history_media_canonical_package WHERE canonical_event_key=?", (event["canonicalEventKey"],)).fetchone()
                    prior_q = conn.execute(
                        "SELECT health,state FROM history_media_audit_queue WHERE canonical_event_key=? ORDER BY run_id DESC LIMIT 1",
                        (event["canonicalEventKey"],),
                    ).fetchone()
                    prior_health = str(prior_q["health"] or "") if prior_q else ""
                    if mode == "FAILED" and (
                        (not pkg or str(pkg["health"]) not in {"DEGRADED", "UNPLAYABLE", "NO_MEDIA", "FAILED", "INCONCLUSIVE"})
                        and prior_health != "INCONCLUSIVE"
                    ):
                        continue
                    if mode == "STALE" and pkg and float(pkg["certified_at"] or 0) >= now - FRESH_SECONDS:
                        continue
                ordinal += 1
                conn.execute(
                    "INSERT INTO history_media_audit_queue(run_id,ordinal,canonical_event_key,event_date,scheduled_key,league,event_id,game,state) VALUES(?,?,?,?,?,?,?,?,?)",
                    (run_id, ordinal, event["canonicalEventKey"], event["date"], event["scheduledKey"], event["league"], event["eventId"], event["game"], "PENDING"),
                )
            conn.execute("UPDATE history_media_audit_run SET total_games=? WHERE id=?", (ordinal, run_id))
            conn.commit()
        return self.run_snapshot(run_id)

    def set_run_state(self, state: str):
        state = str(state or "").upper()
        if state not in {"RUNNING", "PAUSED", "STOPPED"}:
            raise ValueError("invalid run state")
        now = _now()
        with self.lock, closing(self.connect()) as conn:
            row = conn.execute("SELECT id FROM history_media_audit_run ORDER BY id DESC LIMIT 1").fetchone()
            if not row:
                return None
            conn.execute("UPDATE history_media_audit_run SET state=?,updated_at=? WHERE id=?", (state, now, row["id"]))
            conn.commit()
            run_id = int(row["id"])
        return self.run_snapshot(run_id)

    def reset_run(self, recertify=False):
        with self.lock, closing(self.connect()) as conn:
            conn.execute("DELETE FROM history_media_audit_asset_result")
            conn.execute("DELETE FROM history_media_audit_queue")
            conn.execute("DELETE FROM history_media_audit_run")
            if recertify:
                # Keep source/history rows, but clear canonical package decisions and restore audit-managed links.
                conn.execute("DELETE FROM history_media_canonical_package")
                conn.execute(
                    "UPDATE history_event_media SET association_state='ASSIGNED',association_method='MEDIA_AUDIT_RESET',association_evidence='canonical audit reset' WHERE association_method IN (%s)" % ",".join("?" * len(MANAGED_METHODS)),
                    tuple(MANAGED_METHODS),
                )
            conn.commit()
        return {"ok": True, "recertify": bool(recertify)}

    def recover_transient_playable_quarantines(self):
        """Restore recent PLAYED assets falsely quarantined by transient audit failures."""
        now=_now()
        cutoff=now-PLAYABLE_EVIDENCE_FRESH_SECONDS
        restored=[]
        requeued=[]
        with self.lock, closing(self.connect(timeout=2)) as conn:
            rows=conn.execute(
                """SELECT s.asset_key,s.asset_json,s.runtime_success_at,s.runtime_failure_at,
                          s.runtime_failure_reason,em.canonical_event_key
                   FROM history_source_media s
                   JOIN history_event_media em ON em.asset_key=s.asset_key
                   WHERE s.runtime_state='FAILED'
                     AND s.runtime_success_at>=?
                     AND s.runtime_success_at>0
                     AND em.association_method='MEDIA_AUDIT_FAILED'""",
                (cutoff,),
            ).fetchall()
            affected=set()
            for row in rows:
                reason=str(row["runtime_failure_reason"] or "")
                if not _transient_media_failure_reason(reason):
                    continue
                item=_jloads(row["asset_json"],{})
                item["runtimeState"]="playing-confirmed"
                item["verifiedPlayable"]=True
                item["runtimeFailureReason"]=reason
                item["lastAuditTransientFailureReason"]=reason
                item["lastAuditTransientFailureAt"]=float(row["runtime_failure_at"] or now)
                conn.execute(
                    "UPDATE history_source_media SET asset_json=?,runtime_state='PLAYED',updated_at=? WHERE asset_key=?",
                    (_jdumps(item),now,row["asset_key"]),
                )
                conn.execute(
                    """UPDATE history_event_media
                       SET association_state='ASSIGNED',
                           association_method='MEDIA_AUDIT_RETAINED_PLAYABLE',
                           association_evidence=?,
                           updated_at=?
                       WHERE canonical_event_key=? AND asset_key=?""",
                    (
                        f"Recent PLAYED evidence retained after transient audit failure: {reason}",
                        now,row["canonical_event_key"],row["asset_key"],
                    ),
                )
                restored.append(str(row["asset_key"]))
                affected.add(str(row["canonical_event_key"]))

            run=conn.execute("SELECT id,state FROM history_media_audit_run ORDER BY id DESC LIMIT 1").fetchone()
            if run and str(run["state"] or "") in {"RUNNING","PAUSED"} and affected:
                run_id=int(run["id"])
                for event_key in sorted(affected):
                    q=conn.execute(
                        "SELECT ordinal,state,health FROM history_media_audit_queue WHERE run_id=? AND canonical_event_key=?",
                        (run_id,event_key),
                    ).fetchone()
                    if not q or str(q["state"] or "") not in {"DONE","FAILED","SKIPPED","DEFERRED"}:
                        continue
                    conn.execute(
                        """UPDATE history_media_audit_queue
                           SET state='PENDING',phase='RECOVERED_PLAYABLE_EVIDENCE',
                               health='UNTESTED',
                               note='Recent PLAYED evidence restored after transient audit failure',
                               started_at=0,completed_at=0
                           WHERE run_id=? AND ordinal=?""",
                        (run_id,q["ordinal"]),
                    )
                    conn.execute(
                        "DELETE FROM history_media_canonical_package WHERE canonical_event_key=? AND health IN ('UNPLAYABLE','NO_MEDIA','DEGRADED')",
                        (event_key,),
                    )
                    requeued.append(int(q["ordinal"]))
                processed=int(conn.execute(
                    "SELECT COUNT(*) FROM history_media_audit_queue WHERE run_id=? AND state IN ('DONE','FAILED','SKIPPED','DEFERRED')",
                    (run_id,),
                ).fetchone()[0] or 0)
                conn.execute(
                    "UPDATE history_media_audit_run SET processed_games=?,updated_at=?,current_phase='RECOVERED_PLAYABLE_EVIDENCE' WHERE id=?",
                    (processed,now,run_id),
                )
                if requeued:
                    self._sync_run_frontier_conn(conn,run_id,now)
            conn.commit()
        return {"restoredAssets":len(restored),"requeuedOrdinals":requeued}


    def recover_exception_failures(self):
        """Requeue R9/R10 worker exceptions without erasing real media outcomes.

        Normal audit outcomes are written as DONE with HEALTHY/DEGRADED/UNPLAYABLE/
        NO_MEDIA. A queue row in FAILED with no canonical package is therefore an
        infrastructure/worker exception and is safe to retry in deterministic order.
        """
        now = _now()
        with self.lock, closing(self.connect(timeout=2)) as conn:
            run = conn.execute(
                "SELECT * FROM history_media_audit_run ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if not run or str(run["state"] or "") not in {"RUNNING", "PAUSED"}:
                return {"runId": int(run["id"]) if run else 0, "requeued": 0}
            run_id = int(run["id"])
            candidates = conn.execute(
                """SELECT q.ordinal,q.canonical_event_key
                   FROM history_media_audit_queue q
                   LEFT JOIN history_media_canonical_package p
                     ON p.canonical_event_key=q.canonical_event_key
                   WHERE q.run_id=? AND q.state='FAILED'
                     AND q.health IN ('FAILED','UNTESTED')
                     AND p.canonical_event_key IS NULL
                   ORDER BY q.ordinal""",
                (run_id,),
            ).fetchall()
            packaged = conn.execute(
                """SELECT q.ordinal,p.health
                   FROM history_media_audit_queue q
                   JOIN history_media_canonical_package p
                     ON p.canonical_event_key=q.canonical_event_key
                   WHERE q.run_id=? AND q.state='FAILED'
                     AND q.health IN ('FAILED','UNTESTED')
                   ORDER BY q.ordinal""",
                (run_id,),
            ).fetchall()
            for row in candidates:
                conn.execute(
                    """UPDATE history_media_audit_queue
                       SET state='PENDING',phase='RECOVERED_EXCEPTION_RETRY',
                           health='UNTESTED',
                           note='Recovered infrastructure/worker exception for canonical retry',
                           started_at=0,completed_at=0
                       WHERE run_id=? AND ordinal=?""",
                    (run_id, row["ordinal"]),
                )
            for row in packaged:
                conn.execute(
                    """UPDATE history_media_audit_queue
                       SET state='DONE',phase='COMPLETE',health=?,
                           note='Recovered post-canonicalization worker exception from persisted canonical package',
                           completed_at=CASE WHEN completed_at>0 THEN completed_at ELSE ? END
                       WHERE run_id=? AND ordinal=?""",
                    (row["health"], now, run_id, row["ordinal"]),
                )
            # Any ACTIVE row belongs to the old process instance. Make it resumable too.
            conn.execute(
                """UPDATE history_media_audit_queue
                   SET state='PENDING',phase='SERVICE_RESTART_RETRY',
                       note='Audit service restarted; deterministic retry'
                   WHERE run_id=? AND state='ACTIVE'""",
                (run_id,),
            )
            processed = int(conn.execute(
                "SELECT COUNT(*) FROM history_media_audit_queue WHERE run_id=? AND state IN ('DONE','FAILED','SKIPPED','DEFERRED')",
                (run_id,),
            ).fetchone()[0] or 0)
            conn.execute(
                """UPDATE history_media_audit_run
                   SET processed_games=?,current_ordinal=0,current_event_key='',
                       current_phase='RECOVERING_QUEUE',updated_at=?,last_error=''
                   WHERE id=?""",
                (processed, now, run_id),
            )
            conn.commit()
        return {"runId": run_id, "requeued": len(candidates), "recoveredPackages": len(packaged)}

    def run_snapshot(self, run_id=None):
        with closing(self.connect()) as conn:
            if run_id:
                run = conn.execute("SELECT * FROM history_media_audit_run WHERE id=?", (run_id,)).fetchone()
            else:
                run = conn.execute("SELECT * FROM history_media_audit_run ORDER BY id DESC LIMIT 1").fetchone()
            if not run:
                return None
            counts = {r["state"]: int(r["n"]) for r in conn.execute("SELECT state,COUNT(*) n FROM history_media_audit_queue WHERE run_id=? GROUP BY state", (run["id"],)).fetchall()}
            health = {r["health"]: int(r["n"]) for r in conn.execute("SELECT health,COUNT(*) n FROM history_media_audit_queue WHERE run_id=? GROUP BY health", (run["id"],)).fetchall()}
        data = dict(run)
        data["queueStates"] = counts
        data["healthCounts"] = health
        data["progressPct"] = round(100.0 * int(data.get("processed_games") or 0) / max(1, int(data.get("total_games") or 0)), 2)
        return data

    def _sync_run_frontier_conn(self, conn, run_id: int, now=None):
        now = _now() if now is None else now
        frontier = conn.execute(
            "SELECT ordinal,canonical_event_key,phase FROM history_media_audit_queue WHERE run_id=? AND state NOT IN ('DONE','FAILED','SKIPPED','DEFERRED') ORDER BY ordinal ASC LIMIT 1",
            (run_id,),
        ).fetchone()
        if frontier:
            conn.execute(
                "UPDATE history_media_audit_run SET current_ordinal=?,current_event_key=?,current_phase=?,updated_at=? WHERE id=?",
                (frontier["ordinal"], frontier["canonical_event_key"], frontier["phase"] or "PENDING", now, run_id),
            )
        else:
            conn.execute(
                "UPDATE history_media_audit_run SET current_ordinal=0,current_event_key='',current_phase='QUEUE_EMPTY',updated_at=? WHERE id=?",
                (now, run_id),
            )

    def next_queue_item(self, run_id: int, worker_lane: int = 1):
        with self.lock, closing(self.connect()) as conn:
            # Parallel workers claim adjacent PENDING ordinals in deterministic order.
            # They may probe concurrently, but canonical commit order is enforced later.
            row = conn.execute(
                "SELECT * FROM history_media_audit_queue WHERE run_id=? AND state='PENDING' ORDER BY ordinal ASC LIMIT 1",
                (run_id,),
            ).fetchone()
            if not row:
                return None
            now = _now()
            note = f"Claimed by audit lane {int(worker_lane)}"
            conn.execute(
                "UPDATE history_media_audit_queue SET state='ACTIVE',started_at=?,phase='STARTING',note=? WHERE run_id=? AND ordinal=? AND state='PENDING'",
                (now, note, run_id, row["ordinal"]),
            )
            if conn.total_changes <= 0:
                conn.rollback()
                return None
            self._sync_run_frontier_conn(conn, run_id, now)
            conn.commit()
            row = conn.execute("SELECT * FROM history_media_audit_queue WHERE run_id=? AND ordinal=?", (run_id, row["ordinal"])).fetchone()
            return dict(row) if row else None

    def requeue_item(self, run_id: int, ordinal: int, phase="RETRY_PENDING", note=""):
        now = _now()
        with self.lock, closing(self.connect()) as conn:
            conn.execute(
                "UPDATE history_media_audit_queue SET state='PENDING',phase=?,note=? WHERE run_id=? AND ordinal=? AND state='ACTIVE'",
                (phase, str(note or "")[:1000], run_id, ordinal),
            )
            self._sync_run_frontier_conn(conn, run_id, now)
            conn.commit()

    def commit_turn_ready(self, run_id: int, ordinal: int):
        with closing(self.connect()) as conn:
            row = conn.execute(
                "SELECT COUNT(*) n FROM history_media_audit_queue WHERE run_id=? AND ordinal<? AND state NOT IN ('DONE','FAILED','SKIPPED','DEFERRED')",
                (run_id, ordinal),
            ).fetchone()
        return int(row["n"] or 0) == 0

    def queue_phase(self, run_id, ordinal, phase, note=""):
        now = _now()
        with self.lock, closing(self.connect()) as conn:
            conn.execute("UPDATE history_media_audit_queue SET phase=?,note=? WHERE run_id=? AND ordinal=?", (phase, str(note or "")[:1000], run_id, ordinal))
            self._sync_run_frontier_conn(conn, run_id, now)
            conn.commit()

    def finish_queue_item(self, run_id, ordinal, health, note="", failed=False):
        now = _now()
        state = "FAILED" if failed else "DONE"
        with self.lock, closing(self.connect()) as conn:
            conn.execute("UPDATE history_media_audit_queue SET state=?,phase='COMPLETE',health=?,note=?,completed_at=? WHERE run_id=? AND ordinal=?", (state, health, str(note or "")[:1000], now, run_id, ordinal))
            processed = int(conn.execute("SELECT COUNT(*) FROM history_media_audit_queue WHERE run_id=? AND state IN ('DONE','FAILED','SKIPPED','DEFERRED')", (run_id,)).fetchone()[0] or 0)
            conn.execute("UPDATE history_media_audit_run SET processed_games=?,updated_at=?,last_error=? WHERE id=?", (processed, now, str(note or "")[:1000] if failed else "", run_id))
            self._sync_repair_job_conn(conn, run_id, ordinal, health, note, now)
            self._sync_run_frontier_conn(conn, run_id, now)
            conn.commit()

    def defer_queue_item(self, run_id, ordinal, note=""):
        """Terminally defer an audit item for infrastructure uncertainty without failing media."""
        now = _now()
        with self.lock, closing(self.connect()) as conn:
            conn.execute(
                "UPDATE history_media_audit_queue SET state='DEFERRED',phase='DEFERRED_INFRA',health='INCONCLUSIVE',note=?,completed_at=? WHERE run_id=? AND ordinal=?",
                (str(note or "")[:1000], now, run_id, ordinal),
            )
            processed = int(conn.execute(
                "SELECT COUNT(*) FROM history_media_audit_queue WHERE run_id=? AND state IN ('DONE','FAILED','SKIPPED','DEFERRED')",
                (run_id,),
            ).fetchone()[0] or 0)
            conn.execute(
                "UPDATE history_media_audit_run SET processed_games=?,updated_at=?,last_error='' WHERE id=?",
                (processed, now, run_id),
            )
            self._sync_repair_job_conn(conn, run_id, ordinal, "INCONCLUSIVE", note, now)
            self._sync_run_frontier_conn(conn, run_id, now)
            conn.commit()

    def complete_run_if_done(self, run_id):
        with self.lock, closing(self.connect()) as conn:
            remaining = int(conn.execute("SELECT COUNT(*) FROM history_media_audit_queue WHERE run_id=? AND state NOT IN ('DONE','FAILED','SKIPPED','DEFERRED')", (run_id,)).fetchone()[0] or 0)
            if remaining:
                return False
            now = _now()
            conn.execute("UPDATE history_media_audit_run SET state='COMPLETE',completed_at=?,updated_at=?,current_event_key='',current_phase='COMPLETE' WHERE id=?", (now, now, run_id))
            conn.commit()
            return True

    def event_assets(self, canonical_event_key: str):
        with closing(self.connect()) as conn:
            rows = conn.execute(
                """SELECT em.association_state,em.association_method,em.association_evidence,em.association_confidence,em.matcher_version,
                          s.asset_key,s.provider,s.provider_media_id,s.canonical_url,s.title,s.duration_seconds,s.validation_state,
                          s.runtime_state,s.runtime_success_at,s.runtime_failure_at,s.runtime_failure_reason,s.asset_json,s.verified_at,s.updated_at
                   FROM history_event_media em JOIN history_source_media s ON s.asset_key=em.asset_key
                   WHERE em.canonical_event_key=? AND s.scope='GAME' AND (em.association_state='ASSIGNED' OR em.association_method LIKE 'MEDIA_AUDIT_%' OR em.association_method='CANONICAL_MEDIA_AUDIT')
                   ORDER BY s.verified_at DESC,s.updated_at DESC""",
                (canonical_event_key,),
            ).fetchall()
        out = []
        for row in rows:
            item = _jloads(row["asset_json"], {})
            url = _asset_url(item, row["canonical_url"])
            out.append({
                "assetKey": row["asset_key"], "provider": row["provider"], "providerMediaId": row["provider_media_id"],
                "title": row["title"], "durationSeconds": float(row["duration_seconds"] or 0),
                "validationState": row["validation_state"], "runtimeState": row["runtime_state"],
                "runtimeSuccessAt": float(row["runtime_success_at"] or 0), "runtimeFailureAt": float(row["runtime_failure_at"] or 0),
                "runtimeFailureReason": row["runtime_failure_reason"] or "", "associationState": row["association_state"],
                "associationMethod": row["association_method"] or "", "url": url, "youtubeId": _youtube_id(item, url),
                "tier": _tier(item), "item": item,
            })
        return out

    def record_probe(self, run_id, event_key, asset, attempt, result, browser=""):
        """Persist raw probe evidence without letting weak negatives poison runtime health."""
        now = _now()
        reason = str(result.get("reason") or ("PLAYING_TIME_ADVANCED" if result.get("ok") else "UNKNOWN"))[:500]
        hard_failure = bool(result.get("hard")) or _hard_media_failure_reason(reason)
        infra_failure = bool(result.get("infra")) or _infra_failure_reason(reason)
        soft_failure = bool(not result.get("ok") and not hard_failure and not infra_failure)
        probe_state = "PLAYED" if result.get("ok") else ("HARD_FAILED" if hard_failure else ("INFRA_ERROR" if infra_failure else "INCONCLUSIVE"))
        with self.lock, closing(self.connect()) as conn:
            src = conn.execute(
                "SELECT asset_json,runtime_state,runtime_success_at,runtime_failure_at,runtime_failure_reason FROM history_source_media WHERE asset_key=?",
                (asset["assetKey"],),
            ).fetchone()
            item = _jloads(src["asset_json"], {}) if src else {}
            prior_success_at = float(src["runtime_success_at"] or 0) if src else 0.0
            prior_runtime = str(src["runtime_state"] or "UNKNOWN").upper() if src else "UNKNOWN"
            recent_success = bool(
                prior_runtime == "PLAYED" and prior_success_at > 0
                and prior_success_at >= now - PLAYABLE_EVIDENCE_FRESH_SECONDS
            )
            retained_prior_success = bool(not result.get("ok") and not hard_failure and recent_success)

            # Positive evidence promotes to PLAYED. Only definitive hard evidence can
            # revoke global runtime health. Soft/infra evidence is audit-only.
            if result.get("ok"):
                effective_state = "PLAYED"
                item["runtimeState"] = "playing-confirmed"
                item["verifiedPlayable"] = True
                item.pop("runtimeFailureReason", None)
                item.pop("lastAuditTransientFailureReason", None)
                item.pop("lastAuditTransientFailureAt", None)
                item.pop("lastAuditInfraFailureReason", None)
                item.pop("lastAuditInfraFailureAt", None)
            elif hard_failure:
                effective_state = "FAILED"
                item["runtimeState"] = "failed"
                item["verifiedPlayable"] = False
                item["runtimeFailureReason"] = reason
            else:
                effective_state = prior_runtime if prior_runtime in {"PLAYED", "FAILED", "UNKNOWN"} else "UNKNOWN"
                if effective_state == "FAILED" and not _hard_media_failure_reason(str(src["runtime_failure_reason"] or "") if src else ""):
                    effective_state = "UNKNOWN"
                if retained_prior_success:
                    effective_state = "PLAYED"
                    item["runtimeState"] = "playing-confirmed"
                    item["verifiedPlayable"] = True
                if infra_failure:
                    item["lastAuditInfraFailureReason"] = reason
                    item["lastAuditInfraFailureAt"] = now
                else:
                    item["lastAuditTransientFailureReason"] = reason
                    item["lastAuditTransientFailureAt"] = now

            conn.execute(
                """UPDATE history_source_media
                   SET asset_json=?,
                       validation_state=CASE WHEN ? THEN 'VERIFIED' ELSE validation_state END,
                       verified_at=CASE WHEN ? THEN ? ELSE verified_at END,
                       runtime_state=?,
                       runtime_success_at=CASE WHEN ? THEN ? ELSE runtime_success_at END,
                       runtime_failure_at=CASE WHEN ? THEN ? ELSE runtime_failure_at END,
                       runtime_failure_reason=CASE WHEN ? THEN ? WHEN ? THEN '' ELSE runtime_failure_reason END,
                       updated_at=?
                   WHERE asset_key=?""",
                (
                    _jdumps(item),
                    1 if result.get("ok") else 0,
                    1 if result.get("ok") else 0, now,
                    effective_state,
                    1 if result.get("ok") else 0, now,
                    1 if hard_failure else 0, now,
                    1 if hard_failure else 0, reason,
                    1 if result.get("ok") else 0,
                    now, asset["assetKey"],
                ),
            )
            details = {
                "auditRunId": run_id, "generation": AUDIT_GENERATION, "browser": browser,
                "probeOrigin": PROBE_URL, "startupMs": result.get("startupMs"),
                "currentTimeDelta": result.get("currentTimeDelta"), "hard": hard_failure,
                "infra": infra_failure, "soft": soft_failure,
                "effectiveRuntimeState": effective_state,
                "retainedPriorSuccess": retained_prior_success,
                "priorRuntimeState": prior_runtime, "priorRuntimeSuccessAt": prior_success_at,
            }
            conn.execute(
                "INSERT INTO history_media_verification(asset_key,verification_type,state,reason,details_json,verified_at,verification_version) VALUES(?,?,?,?,?,?,?)",
                (asset["assetKey"], "CANONICAL_BROWSER", probe_state, reason, _jdumps(details), now, VERIFICATION_VERSION),
            )
            conn.execute(
                "INSERT INTO history_media_audit_asset_result(run_id,canonical_event_key,asset_key,tier,attempt,state,reason,startup_ms,current_time_delta,browser,probe_origin,tested_at,details_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    run_id, event_key, asset["assetKey"], asset["tier"], attempt, probe_state, reason,
                    float(result.get("startupMs") or 0), float(result.get("currentTimeDelta") or 0),
                    browser, PROBE_URL, now, _jdumps({**result, **details}),
                ),
            )
            conn.commit()
        return effective_state


    def canonicalize(self, run_id, queue_item, selections, health, rehydration_state="", rehydration_reason=""):
        """Publish package preference without treating healthy alternatives as invalid."""
        event_key = queue_item["canonical_event_key"]
        chosen = {k: (v or {}).get("assetKey", "") for k, v in selections.items() if k in {"green", "extended"}}
        blue_keys = [x["assetKey"] for x in selections.get("blue", [])]
        chosen_keys = {v for v in chosen.values() if v} | set(blue_keys)
        preferred = bool(chosen.get("green") or chosen.get("extended"))
        now = _now()
        with self.lock, closing(self.connect()) as conn:
            rows = conn.execute(
                "SELECT asset_key,association_state,association_method FROM history_event_media WHERE canonical_event_key=? AND (association_state='ASSIGNED' OR association_method LIKE 'MEDIA_AUDIT_%' OR association_method='CANONICAL_MEDIA_AUDIT')",
                (event_key,),
            ).fetchall()
            source = {}
            for r in conn.execute(
                "SELECT asset_key,asset_json,runtime_state,runtime_failure_reason,runtime_success_at FROM history_source_media WHERE asset_key IN (SELECT asset_key FROM history_event_media WHERE canonical_event_key=?)",
                (event_key,),
            ).fetchall():
                source[r["asset_key"]] = {
                    "tier": _tier(_jloads(r["asset_json"], {})),
                    "runtime": str(r["runtime_state"] or "UNKNOWN").upper(),
                    "failure": str(r["runtime_failure_reason"] or ""),
                    "successAt": float(r["runtime_success_at"] or 0),
                }
            for row in rows:
                asset_key = row["asset_key"]
                meta = source.get(asset_key, {"tier": "blue", "runtime": "UNKNOWN", "failure": "", "successAt": 0})
                tier = meta["tier"]
                hard_failed = meta["runtime"] == "FAILED" and _hard_media_failure_reason(meta["failure"])
                if hard_failed:
                    state, method, evidence = QUARANTINED, "MEDIA_AUDIT_FAILED", f"definitive hard playback failure in {AUDIT_GENERATION} run {run_id}: {meta['failure']}"
                elif asset_key in chosen_keys:
                    state, method, evidence = ASSIGNED, "CANONICAL_MEDIA_AUDIT", f"primary/default {tier} selected by {AUDIT_GENERATION} run {run_id}"
                else:
                    # Validity and package preference are independent. Healthy or
                    # unproven alternatives remain attached to the game so playback
                    # has immediate recovery options without rediscovery.
                    state = ASSIGNED
                    if meta["runtime"] == "PLAYED":
                        method = "MEDIA_AUDIT_FALLBACK_AVAILABLE"
                        evidence = f"playable {tier} retained as non-default fallback; canonical package preference stored separately"
                    else:
                        method = "MEDIA_AUDIT_ALTERNATE_AVAILABLE"
                        evidence = f"non-hard-failed {tier} retained as alternate; not selected in default canonical package"
                conn.execute(
                    "UPDATE history_event_media SET association_state=?,association_method=?,association_evidence=?,updated_at=? WHERE canonical_event_key=? AND asset_key=?",
                    (state, method, evidence, now, event_key, asset_key),
                )
            conn.execute(
                """INSERT INTO history_media_canonical_package(canonical_event_key,audit_run_id,health,gold_asset_key,green_asset_key,purple_asset_key,blue_asset_keys_json,preferred_complete,preferred_playable,rehydration_state,rehydration_reason,certified_at,worker_generation,details_json)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(canonical_event_key) DO UPDATE SET audit_run_id=excluded.audit_run_id,health=excluded.health,gold_asset_key=excluded.gold_asset_key,green_asset_key=excluded.green_asset_key,purple_asset_key=excluded.purple_asset_key,blue_asset_keys_json=excluded.blue_asset_keys_json,preferred_complete=excluded.preferred_complete,preferred_playable=excluded.preferred_playable,rehydration_state=excluded.rehydration_state,rehydration_reason=excluded.rehydration_reason,certified_at=excluded.certified_at,worker_generation=excluded.worker_generation,details_json=excluded.details_json""",
                (event_key, run_id, health, chosen.get("gold", ""), chosen.get("green", ""), chosen.get("extended", ""), _jdumps(blue_keys), 1 if chosen.get("green") and chosen.get("extended") else 0, 1 if preferred else 0, rehydration_state, rehydration_reason, now, AUDIT_GENERATION, _jdumps({"selections": {"gold": chosen.get("gold", ""), "green": chosen.get("green", ""), "purple": chosen.get("extended", ""), "blue": blue_keys}, "preferenceSeparatedFromValidity": True})),
            )
            conn.commit()
        return {"health": health, "preferredPlayable": preferred, "selected": chosen, "blue": blue_keys}

    def inventory(self, limit=100, offset=0, league="", health="", search=""):
        """SQL-filtered/paginated operator inventory; never load the full catalog into memory."""
        limit = max(1, min(500, int(limit or 100)))
        offset = max(0, int(offset or 0))
        league = str(league or "").upper()
        health = str(health or "").upper()
        search = str(search or "").strip().lower()
        today = _today()
        health_expr = """CASE
            WHEN q.health='INCONCLUSIVE' THEN 'INCONCLUSIVE'
            WHEN p.health IS NOT NULL AND p.health<>'' THEN p.health
            WHEN e.final_at>0 OR e.event_date<? THEN 'UNTESTED'
            ELSE 'WAITING_FINAL' END"""
        where = ["e.event_date<=?"]
        params = [today]
        if league:
            where.append("UPPER(e.league)=?"); params.append(league)
        if search:
            where.append("(LOWER(e.event_json) LIKE ? OR LOWER(e.league) LIKE ? OR LOWER(e.event_id) LIKE ?)")
            token = f"%{search}%"; params.extend([token, token, token])
        if health:
            where.append(f"({health_expr})=?"); params.extend([today, health])
        else:
            # health_expr still needs its date parameter in SELECT below
            pass
        where_sql = " AND ".join(where)
        select_health_params = [today]
        # Parameter order is SELECT expression first, then WHERE parameters. When the
        # health expression is repeated in WHERE it consumes one additional today.
        query_params = select_health_params + params
        count_params = list(params)
        latest_cte = "WITH latest_run AS (SELECT id FROM history_media_audit_run ORDER BY id DESC LIMIT 1)"
        joins = """
            FROM history_catalog_event e
            LEFT JOIN history_media_canonical_package p ON p.canonical_event_key=e.canonical_event_key
            LEFT JOIN latest_run lr ON 1=1
            LEFT JOIN history_media_audit_queue q ON q.run_id=lr.id AND q.canonical_event_key=e.canonical_event_key
        """
        with closing(self.connect()) as conn:
            count_sql = latest_cte + " SELECT COUNT(*) " + joins + " WHERE " + where_sql
            total = int(conn.execute(count_sql, tuple(count_params)).fetchone()[0] or 0)
            sql = latest_cte + f"""
                SELECT e.canonical_event_key,e.league,e.event_id,e.event_date,e.event_json,e.final_at,
                       p.certified_at,p.gold_asset_key,p.green_asset_key,p.purple_asset_key,p.blue_asset_keys_json,p.rehydration_state,
                       q.ordinal AS queue_ordinal,q.state AS queue_state,q.phase AS queue_phase,q.health AS queue_health,
                       {health_expr} AS row_health
                {joins}
                WHERE {where_sql}
                ORDER BY CASE WHEN q.ordinal IS NULL THEN 1 ELSE 0 END, q.ordinal ASC, e.event_date DESC, e.canonical_event_key ASC
                LIMIT ? OFFSET ?
            """
            rows = conn.execute(sql, tuple(query_params + [limit, offset])).fetchall()
        out = []
        for row in rows:
            event = _jloads(row["event_json"], {})
            final = _event_final(row["event_date"], row["final_at"], event)
            away, home = _team_name(event, "away"), _team_name(event, "home")
            game = f"{away} @ {home}".strip(" @") or str(row["event_id"])
            row_health = str(row["row_health"] or ("UNTESTED" if final else "WAITING_FINAL"))
            if row_health == "WAITING_FINAL" and final:
                row_health = "UNTESTED"
            out.append({
                "canonicalEventKey": row["canonical_event_key"], "date": row["event_date"], "league": row["league"],
                "eventId": row["event_id"], "game": game, "final": final, "health": row_health,
                "certifiedAt": float(row["certified_at"] or 0), "gold": "",
                "green": str(row["green_asset_key"] or ""), "purple": str(row["purple_asset_key"] or ""),
                "blueCount": len(_jloads(row["blue_asset_keys_json"], [])),
                "rehydrationState": str(row["rehydration_state"] or ""),
                "queueOrdinal": int(row["queue_ordinal"] or 0), "queueState": str(row["queue_state"] or ""),
                "queuePhase": str(row["queue_phase"] or ""),
            })
        return {"rows": out, "total": total, "limit": limit, "offset": offset}

    def event_detail(self, event_key):
        pkg = None
        with closing(self.connect()) as conn:
            row = conn.execute("SELECT * FROM history_media_canonical_package WHERE canonical_event_key=?", (event_key,)).fetchone()
            pkg = dict(row) if row else None
            results = [dict(r) for r in conn.execute("SELECT * FROM history_media_audit_asset_result WHERE canonical_event_key=? ORDER BY tested_at DESC,id DESC LIMIT 100", (event_key,)).fetchall()]
        return {"package": pkg, "assets": self.event_assets(event_key), "results": results}

    def summary(self):
        now = _now()
        with closing(self.connect()) as conn:
            packages = conn.execute("""SELECT health, COUNT(*) n, COUNT(*) FILTER (WHERE certified_at>0) certified,
                                      COUNT(*) FILTER (WHERE certified_at>0 AND certified_at<?) stale
                                      FROM history_media_canonical_package GROUP BY health""",
                                    (now - FRESH_SECONDS,)).fetchall()
            package_counts = {r['health']: r['n'] for r in packages}
            certified = sum(r['certified'] for r in packages)
            stale = sum(r['stale'] for r in packages)
            failed_assets, played_assets = conn.execute("""
                SELECT COUNT(*) FILTER (WHERE runtime_state='FAILED'),
                       COUNT(*) FILTER (WHERE runtime_state='PLAYED') FROM history_source_media""").fetchone()
            total_events = int(conn.execute("SELECT COUNT(*) FROM history_catalog_event WHERE event_date<=?", (_today(),)).fetchone()[0] or 0)
            latest = conn.execute("SELECT id FROM history_media_audit_run ORDER BY id DESC LIMIT 1").fetchone()
            inconclusive = 0
            deferred = 0
            if latest:
                inconclusive, deferred = conn.execute("""
                    SELECT COUNT(*) FILTER (WHERE health='INCONCLUSIVE'),
                           COUNT(*) FILTER (WHERE state='DEFERRED')
                    FROM history_media_audit_queue WHERE run_id=?""", (latest['id'],)).fetchone()
        return {"games": total_events, "certifiedGames": certified, "staleGames": stale, "health": package_counts, "playedAssets": played_assets, "failedAssets": failed_assets, "inconclusiveGames": inconclusive, "deferredInfraGames": deferred}

    def rehydration_manifest(self):
        """Export actionable repair work, including non-destructive inconclusive/deferred audit outcomes."""
        with closing(self.connect()) as conn:
            package_rows = conn.execute(
                """SELECT p.*,e.league,e.event_id,e.event_date,e.event_json
                   FROM history_media_canonical_package p
                   JOIN history_catalog_event e ON e.canonical_event_key=p.canonical_event_key
                   WHERE p.rehydration_state<>'' OR p.health IN ('UNPLAYABLE','NO_MEDIA','DEGRADED')
                   ORDER BY e.event_date DESC,e.league,e.event_id"""
            ).fetchall()
            latest = conn.execute("SELECT id FROM history_media_audit_run ORDER BY id DESC LIMIT 1").fetchone()
            queue_rows = []
            if latest:
                queue_rows = conn.execute(
                    """SELECT q.*,e.event_json
                       FROM history_media_audit_queue q
                       JOIN history_catalog_event e ON e.canonical_event_key=q.canonical_event_key
                       WHERE q.run_id=? AND (q.health='INCONCLUSIVE' OR q.state='DEFERRED')
                       ORDER BY q.event_date DESC,q.ordinal""",
                    (latest["id"],),
                ).fetchall()
        games = []
        seen = set()
        for row in package_rows:
            event = _jloads(row["event_json"], {})
            key = str(row["canonical_event_key"])
            seen.add(key)
            games.append({
                "date": row["event_date"], "league": row["league"], "eventId": row["event_id"], "canonicalEventKey": key,
                "game": f"{_team_name(event,'away')} @ {_team_name(event,'home')}".strip(" @"), "health": row["health"],
                "rehydrationState": row["rehydration_state"], "reason": row["rehydration_reason"],
                "canonicalGreen": row["green_asset_key"], "canonicalPurple": row["purple_asset_key"], "canonicalBlue": _jloads(row["blue_asset_keys_json"], []),
            })
        for row in queue_rows:
            key = str(row["canonical_event_key"])
            if key in seen:
                continue
            event = _jloads(row["event_json"], {})
            games.append({
                "date": row["event_date"], "league": row["league"], "eventId": row["event_id"], "canonicalEventKey": key,
                "game": str(row["game"] or f"{_team_name(event,'away')} @ {_team_name(event,'home')}".strip(" @")),
                "health": "INCONCLUSIVE", "rehydrationState": "RECERTIFICATION_REQUIRED",
                "reason": str(row["note"] or row["phase"] or "Audit evidence inconclusive"),
                "canonicalGreen": "", "canonicalPurple": "", "canonicalBlue": [],
            })
        return {"generatedAt": _now(), "generation": AUDIT_GENERATION, "games": games}

    def recover_healthy_audit_alternatives(self):
        """Undo old audit quarantine decisions that represented preference or soft/infra failure, not invalidity."""
        now = _now(); cutoff = now - PLAYABLE_EVIDENCE_FRESH_SECONDS
        restored = 0; reset_nonhard = 0; preserved_recent = 0
        affected = set(); requeued = []; removed_false_packages = 0
        with self.lock, closing(self.connect(timeout=2)) as conn:
            rows = conn.execute(
                """SELECT em.canonical_event_key,em.asset_key,em.association_method,
                          s.runtime_state,s.runtime_success_at,s.runtime_failure_reason
                   FROM history_event_media em JOIN history_source_media s ON s.asset_key=em.asset_key
                   WHERE em.association_state='QUARANTINED' AND em.association_method IN
                     ('MEDIA_AUDIT_SUPERSEDED','MEDIA_AUDIT_BLUE_SUPPRESSED','MEDIA_AUDIT_NON_CANONICAL','MEDIA_AUDIT_FAILED')"""
            ).fetchall()
            for row in rows:
                runtime_state = str(row["runtime_state"] or "").upper()
                reason = str(row["runtime_failure_reason"] or "")
                hard = runtime_state == "FAILED" and _hard_media_failure_reason(reason)
                if hard:
                    continue
                success_at = float(row["runtime_success_at"] or 0)
                # R11 could globally mark a soft/infra timeout as FAILED. Preserve
                # positive evidence when it exists; otherwise clear only the stale
                # negative authority back to UNKNOWN.
                if runtime_state == "FAILED":
                    if success_at > 0 and success_at >= cutoff:
                        conn.execute(
                            "UPDATE history_source_media SET runtime_state='PLAYED',runtime_failure_reason='',updated_at=? WHERE asset_key=?",
                            (now, row["asset_key"]),
                        )
                        runtime_state = "PLAYED"
                        preserved_recent += 1
                    else:
                        conn.execute(
                            "UPDATE history_source_media SET runtime_state='UNKNOWN',runtime_failure_reason='',updated_at=? WHERE asset_key=?",
                            (now, row["asset_key"]),
                        )
                        runtime_state = "UNKNOWN"
                    reset_nonhard += 1
                    affected.add(str(row["canonical_event_key"]))
                method = "MEDIA_AUDIT_FALLBACK_AVAILABLE" if runtime_state == "PLAYED" else "MEDIA_AUDIT_ALTERNATE_AVAILABLE"
                conn.execute(
                    "UPDATE history_event_media SET association_state='ASSIGNED',association_method=?,association_evidence=?,updated_at=? WHERE canonical_event_key=? AND asset_key=?",
                    (method, "Restored by R12: package preference/soft audit evidence no longer quarantines valid media", now, row["canonical_event_key"], row["asset_key"]),
                )
                restored += 1

            # A prior R11 UNPLAYABLE/NO_MEDIA package may have been caused solely by
            # soft/infra failures that R12 just stripped of negative authority. Remove
            # those false packages and requeue the same ordinal when a live run exists.
            false_package_events = set()
            for event_key in sorted(affected):
                pkg = conn.execute(
                    "SELECT health FROM history_media_canonical_package WHERE canonical_event_key=?",
                    (event_key,),
                ).fetchone()
                if pkg and str(pkg["health"] or "").upper() in {"UNPLAYABLE", "NO_MEDIA"}:
                    conn.execute("DELETE FROM history_media_canonical_package WHERE canonical_event_key=?", (event_key,))
                    false_package_events.add(event_key)
                    removed_false_packages += 1

            run = conn.execute("SELECT id,state FROM history_media_audit_run ORDER BY id DESC LIMIT 1").fetchone()
            if run and str(run["state"] or "") in {"RUNNING", "PAUSED"} and false_package_events:
                run_id = int(run["id"])
                for event_key in sorted(false_package_events):
                    q = conn.execute(
                        "SELECT ordinal,state FROM history_media_audit_queue WHERE run_id=? AND canonical_event_key=?",
                        (run_id, event_key),
                    ).fetchone()
                    if not q or str(q["state"] or "") not in {"DONE", "FAILED", "SKIPPED", "DEFERRED"}:
                        continue
                    conn.execute(
                        """UPDATE history_media_audit_queue
                           SET state='PENDING',phase='RECOVERED_NONHARD_FAILURE',health='UNTESTED',
                               note='R12 removed false hard-failure authority; clean recertification required',
                               started_at=0,completed_at=0
                           WHERE run_id=? AND ordinal=?""",
                        (run_id, q["ordinal"]),
                    )
                    requeued.append(int(q["ordinal"]))
                if requeued:
                    processed = int(conn.execute(
                        "SELECT COUNT(*) FROM history_media_audit_queue WHERE run_id=? AND state IN ('DONE','FAILED','SKIPPED','DEFERRED')",
                        (run_id,),
                    ).fetchone()[0] or 0)
                    conn.execute(
                        "UPDATE history_media_audit_run SET processed_games=?,updated_at=?,current_phase='RECOVERED_NONHARD_FAILURE' WHERE id=?",
                        (processed, now, run_id),
                    )
                    self._sync_run_frontier_conn(conn, run_id, now)
            conn.commit()
        return {
            "restoredAlternatives": restored,
            "resetNonHardFailures": reset_nonhard,
            "preservedRecentPlayable": preserved_recent,
            "removedFalsePackages": removed_false_packages,
            "requeuedOrdinals": requeued,
        }


class BrowserProbe:
    def __init__(self):
        self.driver = None
        self.workspace = None
        self.opened = 0.0
        self.lock = threading.RLock()
        self.browser = ""
        self.last_error = ""
        self.restart_count = 0

    def close(self):
        with self.lock:
            if self.driver:
                try:
                    self.driver.quit()
                except Exception:
                    pass
                self.driver = None
            if self.workspace:
                try:
                    self.workspace.cleanup()
                except OSError:
                    pass
                self.workspace = None

    def restart(self):
        self.close()
        self.restart_count += 1

    def _ensure(self):
        with self.lock:
            if self.driver and self.workspace and time.monotonic() - self.opened >= sbb_browser_space.PROFILE_MAX_AGE:
                self.restart()  # Only between probes, never during a certification.
            if self.driver:
                return self.driver
            from selenium import webdriver
            from selenium.webdriver.chrome.options import Options
            options = Options()
            for arg in (
                "--headless=new", "--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu",
                "--mute-audio", "--autoplay-policy=no-user-gesture-required", "--window-size=1280,720",
                "--disable-background-timer-throttling", "--disable-backgrounding-occluded-windows",
                "--disable-renderer-backgrounding", "--disable-component-update", "--disable-default-apps",
            ):
                options.add_argument(arg)
            driver, self.workspace = sbb_browser_space.launch(webdriver, options, STATE_DIR)
            self.driver = driver
            self.opened = time.monotonic()
            driver.set_page_load_timeout(30)
            driver.set_script_timeout(40)
            caps = driver.capabilities or {}
            self.browser = f"Chrome {caps.get('browserVersion','?')} / chromedriver {((caps.get('chrome') or {}).get('chromedriverVersion') or '?').split(' ')[0]}"
            self.last_error = ""
            return driver

    def probe(self, asset):
        url = str(asset.get("url") or "")
        youtube_id = str(asset.get("youtubeId") or "")
        if not youtube_id and IMAGE_RE.search(url):
            return {"ok": False, "hard": True, "infra": False, "reason": "NON_VIDEO_MEDIA_URL", "startupMs": 0, "currentTimeDelta": 0}
        if not youtube_id and not url:
            return {"ok": False, "hard": True, "infra": False, "reason": "MEDIA_URL_MISSING", "startupMs": 0, "currentTimeDelta": 0}
        payload = {"kind": "youtube" if youtube_id else "direct", "youtubeId": youtube_id, "url": url, "assetKey": asset.get("assetKey")}
        with self.lock:
            # Chrome/ChromeDriver creation is itself audit infrastructure. Keep it
            # inside the protected boundary so localhost ReadTimeoutError can never
            # escape as a media failure or terminal queue failure.
            try:
                driver = self._ensure()
                driver.get(PROBE_URL + ("?worker=" + AUDIT_GENERATION + "&t=" + str(int(_now()))))
                result = driver.execute_async_script(
                    """const input=arguments[0], done=arguments[arguments.length-1];
                    const finish=(v)=>done(v||{ok:false,reason:'EMPTY_PROBE_RESULT'});
                    if(!window.SBB_MEDIA_PROBE||!window.SBB_MEDIA_PROBE.probe){finish({ok:false,hard:false,infra:true,reason:'PROBE_PAGE_NOT_READY'});return;}
                    window.SBB_MEDIA_PROBE.probe(input).then(finish).catch(e=>finish({ok:false,hard:false,infra:true,reason:'PROBE_EXCEPTION',message:String(e&&e.message||e)}));""",
                    payload,
                )
                if not isinstance(result, dict):
                    return {"ok": False, "hard": False, "infra": True, "reason": "INVALID_PROBE_RESULT"}
                if _infra_failure_reason(result.get("reason")):
                    result["infra"] = True
                return result
            except Exception as exc:
                result = _infra_result_from_exception(exc)
                self.last_error = result.get("message") or result.get("reason")
                self.close()
                return result


class AuditRunReplaced(RuntimeError):
    """Raised when a queued DB write belongs to a stopped/replaced audit run."""


class SerializedAuditDbWriter(threading.Thread):
    """One SQLite writer for all audit lanes.

    Browser lanes may probe concurrently, but every audit-owned SQLite mutation is
    funneled through this queue. A transient SQLite writer lock therefore delays the
    commit without discarding the already-completed browser result or replaying media.
    """
    daemon = True

    def __init__(self, store: AuditStore):
        super().__init__(name="canonical-media-audit-db-writer")
        self.store = store
        self.jobs = queue.Queue(maxsize=DB_WRITE_QUEUE_MAX)
        self.stop_event = threading.Event()
        self.lock = threading.RLock()
        self.active = {}
        self.last_error = ""
        self.last_commit_at = 0.0
        self.lock_retries = 0
        self.completed_writes = 0

    def stop(self):
        self.stop_event.set()

    def snapshot(self):
        with self.lock:
            active = dict(self.active or {})
            return {
                "alive": self.is_alive(),
                "state": "LOCKED" if active.get("locked") else ("WRITING" if active else "IDLE"),
                "queueDepth": self.jobs.qsize(),
                "activeOperation": active.get("operation", ""),
                "activeRunId": int(active.get("runId") or 0),
                "activeOrdinal": int(active.get("ordinal") or 0),
                "activeEvent": active.get("eventKey", ""),
                "activeLane": int(active.get("lane") or 0),
                "lockRetries": int(self.lock_retries),
                "lastError": self.last_error,
                "lastCommitAt": self.last_commit_at,
                "completedWrites": int(self.completed_writes),
            }

    def submit(self, operation, method_name, *args, run_id=0, ordinal=0, event_key="", lane=0, **kwargs):
        if self.stop_event.is_set():
            raise AuditRunReplaced("DB_WRITER_STOPPED")
        job = {
            "operation": str(operation or method_name),
            "method": str(method_name),
            "args": args,
            "kwargs": kwargs,
            "runId": int(run_id or 0),
            "ordinal": int(ordinal or 0),
            "eventKey": str(event_key or ""),
            "lane": int(lane or 0),
            "done": threading.Event(),
            "result": None,
            "error": None,
            "queuedAt": _now(),
        }
        self.jobs.put(job)
        while not job["done"].wait(0.25):
            if self.stop_event.is_set():
                raise AuditRunReplaced("DB_WRITER_STOPPED")
        if job["error"] is not None:
            raise job["error"]
        return job["result"]

    def _run_is_current(self, run_id):
        if not run_id:
            return True
        state = self.store.exact_run_state(int(run_id))
        return bool(state and state != "STOPPED")

    def run(self):
        while not self.stop_event.is_set() or not self.jobs.empty():
            try:
                job = self.jobs.get(timeout=0.25)
            except queue.Empty:
                continue
            with self.lock:
                self.active = {
                    "operation": job["operation"], "runId": job["runId"],
                    "ordinal": job["ordinal"], "eventKey": job["eventKey"],
                    "lane": job["lane"], "locked": False,
                }
            try:
                while not self.stop_event.is_set():
                    try:
                        if job["runId"] and not self._run_is_current(job["runId"]):
                            raise AuditRunReplaced(
                                f"Run {job['runId']} was replaced before DB commit: {job['operation']}"
                            )
                        method = getattr(self.store, job["method"])
                        job["result"] = method(*job["args"], **job["kwargs"])
                        with self.lock:
                            self.last_error = ""
                            self.last_commit_at = _now()
                            self.completed_writes += 1
                            self.active["locked"] = False
                        break
                    except sqlite3.OperationalError as exc:
                        if not _is_db_locked(exc):
                            raise
                        with self.lock:
                            self.lock_retries += 1
                            self.last_error = f"{type(exc).__name__}: {exc}"
                            self.active["locked"] = True
                        # Preserve this exact queued result and retry the database write.
                        # Do not return control to the browser lane, so media is never
                        # replayed merely because SQLite's single writer is occupied.
                        time.sleep(DB_LOCK_RETRY_SECONDS)
                else:
                    raise AuditRunReplaced("DB_WRITER_STOPPED")
            except Exception as exc:
                job["error"] = exc
                with self.lock:
                    self.last_error = f"{type(exc).__name__}: {exc}"
            finally:
                with self.lock:
                    self.active = {}
                job["done"].set()
                self.jobs.task_done()


class CanonicalAuditWorker(threading.Thread):
    daemon = True

    def __init__(self, store: AuditStore, probe: BrowserProbe, db_writer: SerializedAuditDbWriter, worker_lane: int = 1):
        self.worker_lane = int(worker_lane)
        super().__init__(name=f"canonical-media-audit-{self.worker_lane}")
        self.store, self.probe, self.db_writer = store, probe, db_writer
        self.stop_event = threading.Event()
        self.current = {}
        self.last_error = ""
        self.exception_retries = {}
        self.diag_lock = threading.RLock()
        self.diagnostics = {
            "state": "IDLE",
            "phase": "IDLE",
            "phaseStartedAt": _now(),
            "lastProgressAt": _now(),
            "waitingReason": "",
            "dbState": "READY",
            "dbOperation": "",
            "dbLockRetries": 0,
            "lastDbLockAt": 0,
            "lastDbRecoveryAt": 0,
            "candidateTier": "",
            "candidateIndex": 0,
            "candidateCount": 0,
            "assetKey": "",
            "assetTitle": "",
            "assetProvider": "",
            "probeAttempt": 0,
            "probeMaxAttempts": SOFT_RETRIES,
            "lastProbeResult": "",
            "discoveryPass": 0,
            "discoveryMaxPasses": DISCOVERY_PASSES,
            "discoveryResult": "",
            "dbAssetCount": 0,
            "productionMediaCount": 0,
            "productionPlayableCount": 0,
            "productionPlanState": "",
            "lastOperation": "",
            "workerLane": self.worker_lane,
            "workerCount": AUDIT_WORKER_COUNT,
            "pendingDbWrite": "",
            "pendingDbWriteState": "",
        }
        self.trace = deque(maxlen=120)

    def stop(self):
        self.stop_event.set()
        self.probe.close()

    def _trace(self, level, message, **details):
        row = {"at": _now(), "level": str(level or "INFO").upper(), "message": str(message or "")[:1000]}
        if details:
            row["details"] = details
        with self.diag_lock:
            self.trace.append(row)

    def _diag(self, phase=None, progress=False, **patch):
        now = _now()
        with self.diag_lock:
            if phase is not None and str(phase) != str(self.diagnostics.get("phase") or ""):
                self.diagnostics["phase"] = str(phase)
                self.diagnostics["phaseStartedAt"] = now
            if progress:
                self.diagnostics["lastProgressAt"] = now
            for key, value in patch.items():
                self.diagnostics[key] = value

    def snapshot(self):
        with self.diag_lock:
            data = dict(self.diagnostics)
            data["trace"] = list(self.trace)[-80:]
        data["phaseAgeSeconds"] = max(0, round(_now() - float(data.get("phaseStartedAt") or _now()), 1))
        data["idleSinceProgressSeconds"] = max(0, round(_now() - float(data.get("lastProgressAt") or _now()), 1))
        return data

    def _db_op(self, operation):
        self._diag(dbOperation=operation, lastOperation=operation)

    def _db_recovered(self):
        snap = self.snapshot()
        if snap.get("dbState") == "LOCKED":
            if _is_db_locked(sqlite3.OperationalError(self.last_error)):
                self.last_error = ""
            self._diag(dbState="READY", waitingReason="", lastDbRecoveryAt=_now(), progress=True)
            self._trace("INFO", "SQLite write lock recovered; retrying same queue ordinal")
        else:
            self._diag(dbState="READY")

    def _reset_event_evidence(self):
        self.event_evidence = {"infra": [], "soft": [], "hard": [], "compatibility": []}

    def _note_event_evidence(self, kind, reason):
        if not hasattr(self, "event_evidence"):
            self._reset_event_evidence()
        bucket = self.event_evidence.setdefault(kind, [])
        reason = str(reason or "UNKNOWN")
        if reason not in bucket:
            bucket.append(reason)

    def _write(self, operation, method_name, *args, run_id=0, ordinal=0, event_key="", pending_phase="", pending_note="", **kwargs):
        previous_phase = self.snapshot().get("phase") or "RUNNING"
        self._db_op(operation)
        if pending_phase:
            self._diag(
                phase=pending_phase, dbState="QUEUED", pendingDbWrite=operation,
                pendingDbWriteState="QUEUED", waitingReason=pending_note or f"Waiting for serialized DB writer: {operation}"
            )
        try:
            value = self.db_writer.submit(
                operation, method_name, *args, run_id=run_id, ordinal=ordinal,
                event_key=event_key, lane=self.worker_lane, **kwargs
            )
            self._diag(
                dbState="READY", pendingDbWrite="", pendingDbWriteState="SAVED",
                waitingReason="", progress=True
            )
            if pending_phase:
                self._diag(phase=previous_phase)
            return value
        except AuditRunReplaced:
            self._diag(
                dbState="READY", pendingDbWrite="", pendingDbWriteState="DISCARDED",
                waitingReason="Audit run was stopped/replaced before queued DB commit"
            )
            raise

    def run(self):
        while not self.stop_event.is_set():
            try:
                self._db_op("read active run")
                run = self.store.active_run()
                self._db_recovered()
                if not run or run["state"] not in {"RUNNING", "PAUSED"}:
                    self._diag(state="IDLE" if not run else str(run["state"]), phase="IDLE" if not run else str(run["state"]), waitingReason="")
                    time.sleep(1.0)
                    continue
                if run["state"] == "PAUSED":
                    self._diag(state="PAUSED", phase="PAUSED", waitingReason="Operator paused canonical audit")
                    time.sleep(1.0)
                    continue

                self._db_op("claim next deterministic queue ordinal")
                item = self._write(
                    "claim next deterministic queue ordinal", "next_queue_item",
                    int(run["id"]), self.worker_lane, run_id=int(run["id"])
                )
                self._db_recovered()
                if not item:
                    self._db_op("complete run if queue empty")
                    self._write(
                        "complete run if queue empty", "complete_run_if_done", int(run["id"]),
                        run_id=int(run["id"])
                    )
                    self._diag(state="RUNNING", phase="QUEUE_EMPTY", progress=True)
                    time.sleep(1.0)
                    continue

                self.current = {
                    "runId": run["id"], "ordinal": item["ordinal"], "event": item["canonical_event_key"],
                    "game": item["game"], "phase": item["phase"], "league": item["league"], "eventId": item["event_id"],
                }
                self._diag(
                    state="RUNNING", phase=str(item.get("phase") or "STARTING"), progress=True,
                    waitingReason="", ordinal=int(item["ordinal"]), runId=int(run["id"]),
                    eventKey=item["canonical_event_key"], game=item["game"], league=item["league"],
                    candidateTier="", candidateIndex=0, candidateCount=0, assetKey="", assetTitle="", assetProvider="",
                    probeAttempt=0, lastProbeResult="", discoveryPass=0, discoveryResult="",
                )
                self._trace("INFO", f"Lane {self.worker_lane} • Queue #{item['ordinal']} started: {item['game']}", league=item["league"], event=item["canonical_event_key"], lane=self.worker_lane)

                try:
                    result = self.audit_event(run, item)
                    current_run = self.store.run_snapshot(int(run["id"]))
                    self._db_recovered()
                    if current_run and current_run.get("state") != "STOPPED":
                        self._db_op("finish queue item")
                        if result.get("deferred"):
                            self._write(
                                "defer infrastructure-inconclusive queue item", "defer_queue_item",
                                run["id"], item["ordinal"], result.get("note", ""),
                                run_id=int(run["id"]), ordinal=int(item["ordinal"]),
                                event_key=item["canonical_event_key"], pending_phase="WAITING_DB_COMMIT",
                                pending_note="Infrastructure-inconclusive result complete; waiting to save DEFERRED_INFRA state"
                            )
                        else:
                            self._write(
                                "finish queue item", "finish_queue_item",
                                run["id"], item["ordinal"], result.get("health", "FAILED"),
                                result.get("note", ""), failed=bool(result.get("failed")),
                                run_id=int(run["id"]), ordinal=int(item["ordinal"]),
                                event_key=item["canonical_event_key"], pending_phase="WAITING_DB_COMMIT",
                                pending_note="Audit result complete; waiting for serialized DB commit"
                            )
                        self._db_recovered()
                    self.exception_retries.pop(item["canonical_event_key"], None)
                    self._diag(progress=True, lastResult=result.get("note", ""), waitingReason="")
                    self._trace("INFO", f"Queue #{item['ordinal']} complete: {result.get('health','UNKNOWN')}", note=result.get("note", ""))
                except sqlite3.OperationalError as exc:
                    if not _is_db_locked(exc):
                        raise
                    msg = f"{type(exc).__name__}: {exc}"
                    self.last_error = msg
                    snap = self.snapshot()
                    retries = int(snap.get("dbLockRetries") or 0) + 1
                    self._diag(
                        state="RUNNING", phase="WAITING_DATABASE_LOCK", dbState="LOCKED",
                        dbLockRetries=retries, lastDbLockAt=_now(), waitingReason=msg,
                        lastProbeResult=msg,
                    )
                    self._trace(
                        "WARN", f"SQLite busy outside serialized audit writer on queue #{item['ordinal']}; ordinal returned to pending queue",
                        operation=snap.get("dbOperation") or "", retry=retries, event=item["canonical_event_key"], lane=self.worker_lane
                    )
                    try:
                        self._write(
                            "requeue after non-writer SQLite read contention", "requeue_item",
                            run["id"], item["ordinal"], "WAITING_DATABASE_LOCK", msg,
                            run_id=int(run["id"]), ordinal=int(item["ordinal"]),
                            event_key=item["canonical_event_key"]
                        )
                    except AuditRunReplaced:
                        pass
                    time.sleep(DB_LOCK_RETRY_SECONDS)
                    continue
                except AuditRunReplaced:
                    self._trace("INFO", f"Queue #{item['ordinal']} work discarded because run was stopped/replaced", lane=self.worker_lane)
                    continue
                except Exception as exc:
                    msg = f"{type(exc).__name__}: {exc}"
                    self.last_error = msg
                    key = item["canonical_event_key"]
                    attempt = int(self.exception_retries.get(key) or 0) + 1
                    self.exception_retries[key] = attempt
                    traceback.print_exc()
                    if attempt <= WORKER_EXCEPTION_RETRIES:
                        self._diag(
                            state="RUNNING", phase="RETRY_WORKER_EXCEPTION", waitingReason=msg,
                            exceptionRetry=attempt, exceptionRetryMax=WORKER_EXCEPTION_RETRIES,
                        )
                        self._trace(
                            "WARN", f"Worker exception on queue #{item['ordinal']}; retrying same ordinal",
                            error=msg, retry=attempt, maxRetries=WORKER_EXCEPTION_RETRIES
                        )
                        try:
                            self._write(
                                "persist worker exception retry phase", "queue_phase",
                                run["id"], item["ordinal"], "RETRY_WORKER_EXCEPTION",
                                f"{msg} • retry {attempt}/{WORKER_EXCEPTION_RETRIES}",
                                run_id=int(run["id"]), ordinal=int(item["ordinal"]),
                                event_key=item["canonical_event_key"]
                            )
                            self._write(
                                "requeue worker exception", "requeue_item",
                                run["id"], item["ordinal"], "RETRY_WORKER_EXCEPTION",
                                f"{msg} • retry {attempt}/{WORKER_EXCEPTION_RETRIES}",
                                run_id=int(run["id"]), ordinal=int(item["ordinal"]),
                                event_key=item["canonical_event_key"]
                            )
                            self._db_recovered()
                        except sqlite3.OperationalError as db_exc:
                            if _is_db_locked(db_exc):
                                self._diag(
                                    phase="WAITING_DATABASE_LOCK", dbState="LOCKED",
                                    dbLockRetries=int(self.snapshot().get("dbLockRetries") or 0)+1,
                                    lastDbLockAt=_now(), waitingReason=f"{type(db_exc).__name__}: {db_exc}"
                                )
                                try:
                                    self._write(
                                        "requeue worker exception after read contention", "requeue_item",
                                        run["id"], item["ordinal"], "RETRY_WORKER_EXCEPTION",
                                        f"{msg} • retry {attempt}/{WORKER_EXCEPTION_RETRIES}",
                                        run_id=int(run["id"]), ordinal=int(item["ordinal"]),
                                        event_key=item["canonical_event_key"]
                                    )
                                except AuditRunReplaced:
                                    pass
                            else:
                                raise
                        time.sleep(min(10.0, 1.5 * attempt))
                        continue

                    current_run = self.store.run_snapshot(int(run["id"]))
                    if current_run and current_run.get("state") != "STOPPED":
                        self._db_op("terminal worker exception after bounded retries")
                        self._write(
                            "defer terminal worker infrastructure exception", "defer_queue_item",
                            run["id"], item["ordinal"],
                            f"Audit infrastructure exception exhausted {WORKER_EXCEPTION_RETRIES} retries: {msg}",
                            run_id=int(run["id"]), ordinal=int(item["ordinal"]),
                            event_key=item["canonical_event_key"], pending_phase="WAITING_DB_COMMIT",
                            pending_note="Worker infrastructure exception exhausted; saving DEFERRED_INFRA without penalizing media"
                        )
                    self._trace("ERROR", f"Queue #{item['ordinal']} deferred after terminal worker infrastructure exception", error=msg)
                finally:
                    self.current = {}

                self._db_op("complete run if done")
                self._write(
                    "complete run if done", "complete_run_if_done", int(run["id"]),
                    run_id=int(run["id"])
                )
                self._db_recovered()
            except AuditRunReplaced:
                self._diag(state="IDLE", phase="RUN_REPLACED", waitingReason="Audit run was stopped/replaced")
                time.sleep(0.25)
                continue
            except sqlite3.OperationalError as exc:
                if _is_db_locked(exc):
                    msg = f"{type(exc).__name__}: {exc}"
                    self.last_error = msg
                    retries = int(self.snapshot().get("dbLockRetries") or 0) + 1
                    self._diag(
                        state="RUNNING", phase="WAITING_DATABASE_LOCK", dbState="LOCKED",
                        dbLockRetries=retries, lastDbLockAt=_now(), waitingReason=msg
                    )
                    self._trace("WARN", "SQLite busy outside event transaction; worker will retry", retry=retries)
                    time.sleep(DB_LOCK_RETRY_SECONDS)
                    continue
                self.last_error = f"{type(exc).__name__}: {exc}"
                traceback.print_exc()
                time.sleep(3)
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                self._diag(state="ERROR", phase="WORKER_LOOP_ERROR", waitingReason=self.last_error)
                self._trace("ERROR", "Worker loop error", error=self.last_error)
                traceback.print_exc()
                time.sleep(3)

    def _probe_candidate(self, run_id, event_key, asset, *, tier="", index=0, count=0):
        last = None
        media_attempt = 0
        infra_attempt = 0
        while not self.stop_event.is_set():
            self._db_op("read run state before media probe")
            current = self.store.run_snapshot(run_id)
            self._db_recovered()
            if not current or current.get("state") == "STOPPED":
                return {"ok": False, "hard": False, "infra": True, "reason": "RUN_STOPPED"}
            if current.get("state") == "PAUSED":
                self._diag(phase="PAUSED", waitingReason="Operator paused canonical audit")
                time.sleep(1); continue

            self._diag(
                candidateTier=str(tier or asset.get("tier") or "").upper(),
                candidateIndex=int(index or 0), candidateCount=int(count or 0),
                assetKey=asset.get("assetKey") or "", assetTitle=asset.get("title") or "",
                assetProvider=asset.get("provider") or "", probeAttempt=media_attempt + 1,
                probeMaxAttempts=SOFT_RETRIES, waitingReason=""
            )
            result = self.probe.probe(asset)
            current_after_probe = self.store.run_snapshot(run_id)
            if self.stop_event.is_set() or not current_after_probe or current_after_probe.get("state") == "STOPPED":
                self._trace("INFO", "Probe result discarded because audit run was replaced/stopped", event=event_key, asset=asset.get("assetKey"))
                return {"ok": False, "hard": False, "infra": True, "reason": "RUN_REPLACED"}
            reason = str(result.get("reason") or "")
            infra = bool(result.get("infra")) or _infra_failure_reason(reason)
            hard = bool(result.get("hard")) or _hard_media_failure_reason(reason)
            self._diag(lastProbeResult=reason or ("PLAYING_TIME_ADVANCED" if result.get("ok") else "UNKNOWN"))

            if infra:
                infra_attempt += 1
                self._note_event_evidence("infra", reason)
                result["infra"] = True; result["infraAttempt"] = infra_attempt
                # Persist raw infrastructure evidence, but record_probe guarantees it
                # cannot alter runtime state or canonical validity.
                self._write(
                    "persist audit infrastructure probe evidence", "record_probe",
                    run_id, event_key, asset, max(1, media_attempt + 1), result, self.probe.browser,
                    run_id=run_id, ordinal=int(self.current.get("ordinal") or 0), event_key=event_key,
                    pending_phase="PROBE_COMPLETE_WAITING_DB",
                    pending_note=f"Audit infrastructure result ({reason}); waiting for serialized DB writer"
                )
                if infra_attempt >= INFRA_RETRIES:
                    self._diag(phase="DEFERRED_INFRA", waitingReason=f"Audit infrastructure failed {infra_attempt}/{INFRA_RETRIES} independent attempts: {reason}")
                    self._trace("WARN", "Probe infrastructure exhausted; media remains non-failed and event may defer", asset=asset.get("assetKey"), reason=reason, attempts=infra_attempt)
                    result["infraExhausted"] = True
                    return result
                self._diag(phase="RESTARTING_PROBE_INFRA", waitingReason=f"Restarting Chrome after infrastructure failure {infra_attempt}/{INFRA_RETRIES}: {reason}")
                self.probe.restart()
                time.sleep(random.uniform(1.0, 2.5))
                continue

            media_attempt += 1
            if hard:
                result["hard"] = True
                self._note_event_evidence("hard", reason)
            elif not result.get("ok"):
                self._note_event_evidence("soft", reason)

            self._write(
                "persist canonical browser probe result", "record_probe",
                run_id, event_key, asset, media_attempt, result, self.probe.browser,
                run_id=run_id, ordinal=int(self.current.get("ordinal") or 0), event_key=event_key,
                pending_phase="PROBE_COMPLETE_WAITING_DB",
                pending_note=f"{str(tier or asset.get('tier') or '').upper()} probe complete ({reason or 'result'}); waiting for serialized DB writer"
            )
            self._trace(
                "INFO" if result.get("ok") else "WARN",
                f"{str(tier or asset.get('tier') or '').upper()} probe {'PASS' if result.get('ok') else ('HARD FAIL' if hard else 'INCONCLUSIVE')}",
                asset=asset.get("assetKey"), provider=asset.get("provider"), reason=reason, attempt=media_attempt
            )
            last = result
            if result.get("ok") or hard:
                return result
            if media_attempt >= SOFT_RETRIES:
                result["inconclusive"] = True
                return result

            # A second soft-negative observation must be independent: throw away
            # this Chrome session, wait a small jittered interval, then retry.
            self._diag(phase="SOFT_RETRY_FRESH_BROWSER", waitingReason=f"Soft negative {media_attempt}/{SOFT_RETRIES}; recreating Chrome before independent retry")
            self.probe.restart()
            time.sleep(random.uniform(1.5, 3.5))
        return last or {"ok": False, "hard": False, "infra": True, "reason": "NO_RESULT"}

    def _select_one(self, run_id, event_key, candidates, *, tier="", tested=None):
        candidates=list(candidates)
        tested=tested if tested is not None else set()

        def runtime_rank(a):
            state=str(a.get("runtimeState") or "").upper()
            if state=="PLAYED":
                return 0
            if state=="FAILED":
                return 2
            return 1

        candidates.sort(key=lambda a:(
            runtime_rank(a),
            0 if str(a.get("validationState") or "").upper()=="VERIFIED" else 1,
            -float(a.get("durationSeconds") or 0),str(a.get("assetKey")),
        ))
        available=[a for a in candidates if a.get("assetKey") not in tested]
        retained=None
        for idx,asset in enumerate(available,1):
            was_recent_playable=_recent_playable(asset)
            tested.add(asset.get("assetKey"))
            result=self._probe_candidate(
                run_id,event_key,asset,tier=tier or asset.get("tier") or "",
                index=idx,count=len(available)
            )
            if result.get("ok"):
                return asset
            if (
                was_recent_playable
                and not result.get("hard")
                and _transient_media_failure_reason(result.get("reason"))
                and retained is None
            ):
                retained=dict(asset)
                retained["_selectionEvidence"]="RECENT_PLAYBACK_RETAINED"
                retained["_currentProbeWarning"]=str(result.get("reason") or "")
        if retained:
            self._diag(
                lastProbeResult=f"RETAINED_PLAYABLE_AFTER_TRANSIENT_{retained.get('_currentProbeWarning') or 'FAILURE'}",
                waitingReason=""
            )
            self._trace(
                "WARN",
                f"{str(tier or retained.get('tier') or '').upper()} retained from recent PLAYED evidence after transient audit failure",
                asset=retained.get("assetKey"),reason=retained.get("_currentProbeWarning")
            )
            return retained
        return None


    @staticmethod
    def _plan_candidate(item):
        if not isinstance(item, dict):
            return None
        key = str(item.get("assetKey") or HistoryRepository.asset_key_for(item) or "")
        if not key:
            return None
        url = _asset_url(item, str(item.get("canonicalUrl") or ""))
        return {
            "assetKey": key,
            "provider": str(item.get("provider") or item.get("source") or ""),
            "providerMediaId": str(item.get("providerMediaId") or item.get("videoId") or item.get("youtubeId") or ""),
            "title": str(item.get("title") or item.get("name") or key),
            "durationSeconds": (lambda v: (float(v) if str(v or "").replace(".", "", 1).isdigit() else 0.0))(item.get("durationSeconds") or item.get("duration") or 0),
            "validationState": str(item.get("validationState") or ""),
            "runtimeState": str(item.get("runtimeCatalogState") or item.get("runtimeState") or ""),
            "runtimeSuccessAt": float(item.get("runtimeSuccessAt") or 0),
            "runtimeFailureAt": float(item.get("runtimeFailureAt") or 0),
            "runtimeFailureReason": str(item.get("runtimeFailureReason") or ""),
            "associationState": "ASSIGNED",
            "associationMethod": str(item.get("associationMethod") or "PRODUCTION_PLAYBACK_PLAN"),
            "url": url,
            "youtubeId": _youtube_id(item, url),
            "tier": _tier(item),
            "item": item,
        }

    def _production_plan(self, item):
        league = str(item["league"] or "").upper()
        query = urlencode({"date": item["event_date"], "league": league, "eventId": item["event_id"]})
        req = Request(
            MAIN_API + "/api/history/event/media?" + query,
            headers={"User-Agent": f"SportsBigBoard-CanonicalAudit/{APP_VERSION}-{AUDIT_GENERATION}"}
        )
        try:
            with urlopen(req, timeout=30) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            plan = payload.get("plan") if isinstance(payload, dict) else {}
            return {"ok": bool(payload.get("ok", True)), "plan": plan or {}, "reason": "", "compatibility": False}
        except HTTPError as exc:
            try:
                payload = json.loads(exc.read().decode("utf-8"))
            except Exception:
                payload = {}
            raw_reason = str(payload.get("error") or f"HTTP_{exc.code}")
            if raw_reason in {"BAD_HISTORY_EVENT", "HISTORY_EVENT_NOT_FOUND"} and _special_event_league(league):
                return {
                    "ok": False, "plan": {}, "reason": "ENDPOINT_UNSUPPORTED_SPECIAL_EVENT",
                    "rawReason": raw_reason, "compatibility": True,
                }
            return {"ok": False, "plan": {}, "reason": raw_reason, "compatibility": False}
        except Exception as exc:
            return {"ok": False, "plan": {}, "reason": f"PRODUCTION_PLAN_TRANSPORT_{type(exc).__name__.upper()}", "message": str(exc), "infra": True, "compatibility": False}

    def _load_assets_with_production_parity(self, item):
        self._db_op("read normalized event media")
        direct = self.store.event_assets(item["canonical_event_key"])
        self._db_recovered()
        self._diag(dbAssetCount=len(direct))

        self._diag(lastOperation="load production playback plan")
        prod = self._production_plan(item)
        plan = prod.get("plan") or {}
        media = plan.get("media") or []
        playable = plan.get("playable") or []
        production_state = "OK" if prod.get("ok") else (prod.get("reason") or "UNAVAILABLE")
        self._diag(
            productionMediaCount=len(media), productionPlayableCount=len(playable),
            productionPlanState=production_state,
            productionCompatibility=bool(prod.get("compatibility"))
        )
        if prod.get("compatibility"):
            self._note_event_evidence("compatibility", production_state)
        if prod.get("infra"):
            self._note_event_evidence("infra", production_state)

        merged = {str(a.get("assetKey") or ""): dict(a) for a in direct if a.get("assetKey")}
        for raw in media:
            candidate = self._plan_candidate(raw)
            if not candidate:
                continue
            key = candidate["assetKey"]
            if key in merged:
                # Production plan carries browser-facing transport fields. Keep the
                # normalized DB relationship metadata while filling any missing transport.
                for field in ("url", "youtubeId", "title", "tier", "provider", "validationState", "runtimeState"):
                    if not merged[key].get(field) and candidate.get(field):
                        merged[key][field] = candidate[field]
            else:
                merged[key] = candidate

        self._trace(
            "INFO", "Production-plan parity loaded",
            event=item["canonical_event_key"], dbAssets=len(direct),
            productionMedia=len(media), productionPlayable=len(playable),
            productionState=self.snapshot().get("productionPlanState")
        )
        return list(merged.values()), prod

    def _discover_preferred(self, run, item, pass_number=1):
        league = str(item["league"] or "").upper()
        body = _jdumps({
            "date": item["event_date"], "league": league,
            "eventId": item["event_id"], "force": True
        }).encode("utf-8")
        req = Request(
            MAIN_API + "/api/history/event/discover", data=body, method="POST",
            headers={
                "Content-Type": "application/json",
                "User-Agent": f"SportsBigBoard-CanonicalAudit/{APP_VERSION}-{AUDIT_GENERATION}"
            }
        )
        self._diag(
            discoveryPass=pass_number, discoveryMaxPasses=DISCOVERY_PASSES,
            discoveryResult="REQUESTING", waitingReason=""
        )
        self._trace("INFO", f"Targeted discovery pass {pass_number}/{DISCOVERY_PASSES}", event=item["canonical_event_key"])
        while not self.stop_event.is_set():
            self._db_op("read exact run state before targeted discovery")
            current = self.store.run_snapshot(int(run["id"]))
            self._db_recovered()
            if self.stop_event.is_set() or not current or current["state"] in {"STOPPED"}:
                return {"ok": False, "reason": "RUN_REPLACED"}
            if current["state"] == "PAUSED":
                self._diag(phase="PAUSED", waitingReason="Operator paused canonical audit")
                time.sleep(1)
                continue
            try:
                # Rehydration is intentionally serialized even when media probes run
                # in parallel. This prevents a worker pool from stampeding the main
                # discovery backend or amplifying SQLite writer contention.
                with DISCOVERY_SEMAPHORE:
                    with urlopen(req, timeout=DISCOVERY_HTTP_TIMEOUT_SECONDS) as resp:
                        payload = json.loads(resp.read().decode("utf-8"))
                # The request may have been in flight when RESET/START/STOP retired
                # this worker. Verify the exact run still exists before accepting it.
                current_after_request = self.store.run_snapshot(int(run["id"]))
                if self.stop_event.is_set() or not current_after_request or current_after_request.get("state") == "STOPPED":
                    self._trace("INFO", "Discovery response discarded because audit run was replaced/stopped", event=item["canonical_event_key"], passNumber=pass_number)
                    return {"ok": False, "reason": "RUN_REPLACED"}
                result = {"ok": bool(payload.get("ok")), "payload": payload, "reason": str(payload.get("error") or "")}
                self._diag(discoveryResult="OK" if result["ok"] else (result["reason"] or "EMPTY"))
                return result
            except HTTPError as exc:
                try:
                    payload = json.loads(exc.read().decode("utf-8"))
                except Exception:
                    payload = {}
                if exc.code == 423 or payload.get("error") == "SEARCH_PAUSED_BY_PRIORITY":
                    note = "Playback Priority is active; deterministic queue is waiting on this same event."
                    self._diag(phase="WAITING_DISCOVERY_PRIORITY", waitingReason=note, discoveryResult="PRIORITY_BLOCKED")
                    try:
                        self._db_op("persist discovery priority wait")
                        self._write(
                            "persist discovery priority wait", "queue_phase",
                            run["id"], item["ordinal"], "WAITING_DISCOVERY_PRIORITY", note,
                            run_id=int(run["id"]), ordinal=int(item["ordinal"]), event_key=item["canonical_event_key"]
                        )
                        self._db_recovered()
                    except sqlite3.OperationalError:
                        pass
                    time.sleep(DISCOVERY_RETRY_SECONDS)
                    continue
                reason = str(payload.get("error") or f"HTTP_{exc.code}")
                if reason in {"BAD_HISTORY_EVENT", "HISTORY_EVENT_NOT_FOUND"} and _special_event_league(league):
                    reason = "DISCOVERY_ENDPOINT_UNSUPPORTED_SPECIAL_EVENT"
                    self._note_event_evidence("compatibility", reason)
                self._diag(discoveryResult=reason)
                if exc.code in {400, 404}:
                    return {"ok": False, "reason": reason, "compatibility": reason.endswith("UNSUPPORTED_SPECIAL_EVENT")}
                # R11 bounded rehydration repair: one non-priority HTTP failure
                # consumes this discovery pass. The outer DISCOVERY_PASSES loop
                # owns retry count so a single game can never hold the entire
                # deterministic audit queue forever.
                self._diag(waitingReason="Discovery HTTP failure; continuing bounded rehydration")
                self._trace(
                    "WARN", f"Targeted discovery pass {pass_number}/{DISCOVERY_PASSES} HTTP failure; advancing bounded retry",
                    event=item["canonical_event_key"], reason=reason
                )
                return {"ok": False, "reason": reason}
            except (URLError, TimeoutError) as exc:
                reason = f"DISCOVERY_TRANSPORT_{type(exc).__name__.upper()}"
                self._note_event_evidence("infra", reason)
                self._diag(
                    discoveryResult=f"{type(exc).__name__}",
                    waitingReason="Discovery transport timed out; continuing bounded rehydration"
                )
                self._trace(
                    "WARN", f"Targeted discovery pass {pass_number}/{DISCOVERY_PASSES} transport failure; advancing bounded retry",
                    event=item["canonical_event_key"], reason=reason
                )
                return {"ok": False, "reason": reason}
        return {"ok": False, "reason": "WORKER_STOPPED"}

    def audit_event(self, run, item):
        run_id = int(run["id"])
        event_key = item["canonical_event_key"]
        self._reset_event_evidence()
        self._db_op("set LOAD_MEDIA phase")
        self._write("set LOAD_MEDIA phase", "queue_phase", run_id, item["ordinal"], "LOAD_MEDIA", run_id=run_id, ordinal=int(item["ordinal"]), event_key=event_key)
        self._db_recovered()
        self._diag(phase="LOAD_MEDIA", progress=True)

        assets, production = self._load_assets_with_production_parity(item)
        buckets = {tier: [a for a in assets if a["tier"] == tier] for tier in ("gold", "green", "extended", "blue")}
        self._diag(
            candidateCounts={k: len(v) for k, v in buckets.items()},
            lastOperation="classify production + normalized candidates"
        )
        selected = {"gold": None, "green": None, "extended": None, "blue": []}
        tested = set()

        # Supplemental Gold is bounded to one canonical candidate.
        if buckets["gold"]:
            self._db_op("set TEST_GOLD phase")
            self._write("set TEST_GOLD phase", "queue_phase", run_id, item["ordinal"], "TEST_GOLD", run_id=run_id, ordinal=int(item["ordinal"]), event_key=event_key)
            self._db_recovered()
            self._diag(phase="TEST_GOLD")
            selected["gold"] = self._select_one(run_id, event_key, buckets["gold"], tier="GOLD", tested=tested)

        # Verify both preferred tiers when candidates already exist.
        for tier in ("green", "extended"):
            if buckets[tier]:
                phase = "TEST_PURPLE" if tier == "extended" else "TEST_GREEN"
                self._db_op(f"set {phase} phase")
                self._write(f"set {phase} phase", "queue_phase", run_id, item["ordinal"], phase, run_id=run_id, ordinal=int(item["ordinal"]), event_key=event_key)
                self._db_recovered()
                self._diag(phase=phase)
                selected[tier] = self._select_one(
                    run_id, event_key, buckets[tier],
                    tier="PURPLE" if tier == "extended" else "GREEN", tested=tested
                )

        # R16 certification-only policy: the canonical audit never performs discovery.
        # If no preferred recap survives, it verifies bounded existing Blue fallback
        # and immediately publishes the observed health. finish_queue_item() then
        # synchronizes DEGRADED/UNPLAYABLE/NO_MEDIA/INCONCLUSIVE into Repair Engine.
        discovery_reason = ""

        preferred = bool(selected["green"] or selected["extended"])
        if not preferred:
            self._db_op("set BLUE_FALLBACK phase")
            self._write("set BLUE_FALLBACK phase", "queue_phase", run_id, item["ordinal"], "BLUE_FALLBACK", run_id=run_id, ordinal=int(item["ordinal"]), event_key=event_key)
            self._db_recovered()
            self._diag(phase="BLUE_FALLBACK")
            blue_candidates = [a for a in buckets.get("blue", []) if a.get("assetKey") not in tested]
            blue_candidates.sort(key=lambda a: (-float(a.get("durationSeconds") or 0), str(a.get("assetKey"))))
            for idx, asset in enumerate(blue_candidates, 1):
                tested.add(asset.get("assetKey"))
                result = self._probe_candidate(
                    run_id, event_key, asset, tier="BLUE",
                    index=idx, count=len(blue_candidates)
                )
                if result.get("ok"):
                    selected["blue"].append(asset)
                elif _recent_playable(asset) and not result.get("hard") and _transient_media_failure_reason(result.get("reason")):
                    retained_blue=dict(asset)
                    retained_blue["_selectionEvidence"]="RECENT_PLAYBACK_RETAINED"
                    retained_blue["_currentProbeWarning"]=str(result.get("reason") or "")
                    selected["blue"].append(retained_blue)
                    self._trace(
                        "WARN","BLUE retained from recent PLAYED evidence after transient audit failure",
                        asset=asset.get("assetKey"),reason=result.get("reason")
                    )
                if len(selected["blue"]) >= BLUE_FALLBACK_TARGET:
                    break

        evidence = getattr(self, "event_evidence", {"infra": [], "soft": [], "hard": [], "compatibility": []})
        if preferred:
            health = "HEALTHY"
            rehydration_state = ""
            rehydration_reason = ""
        elif selected["blue"] or selected["gold"]:
            health = "DEGRADED"
            rehydration_state = "PREFERRED_MEDIA_REQUIRED"
            rehydration_reason = "No healthy Green/Purple; canonical fallback remains playable"
        elif evidence.get("infra"):
            # Infrastructure uncertainty cannot change canonical health/package.
            note = "Audit infrastructure inconclusive; media/package left untouched: " + ", ".join(evidence["infra"][:5])
            if discovery_reason:
                note += f"; discovery={discovery_reason}"
            return {"health": "INCONCLUSIVE", "note": note, "deferred": True}
        elif evidence.get("soft"):
            # Multiple soft failures, even from independent Chrome sessions, are
            # insufficient to declare the website media dead. Keep existing package.
            note = "Independent soft-negative probes remain inconclusive; canonical package left untouched: " + ", ".join(evidence["soft"][:5])
            return {"health": "INCONCLUSIVE", "note": note}
        elif not assets and evidence.get("compatibility"):
            note = "Special-event production/discovery endpoint does not support this event identity; normalized catalog has no certifiable asset yet"
            return {"health": "INCONCLUSIVE", "note": note}
        elif assets:
            # Reaching here means the available assets produced only definitive hard
            # failures. This is the only path that may declare UNPLAYABLE.
            health = "UNPLAYABLE"
            rehydration_state = "PREFERRED_MEDIA_REQUIRED"
            rehydration_reason = "All assigned media produced definitive hard playback failures"
        else:
            health = "NO_MEDIA"
            rehydration_state = "PREFERRED_MEDIA_REQUIRED"
            rehydration_reason = "No assigned GAME media exists in the current canonical catalog"
        if not preferred and discovery_reason:
            rehydration_reason = f"{rehydration_reason}; discovery={discovery_reason}".strip("; ")

        current_run = self.store.run_snapshot(run_id)
        self._db_recovered()
        if not current_run or current_run.get("state") == "STOPPED":
            return {"health": "SKIPPED", "note": "RUN_STOPPED_BEFORE_CANONICALIZE"}

        # Multiple lanes may probe adjacent games concurrently, but canonical package
        # writes remain strictly ordinal. This preserves the audit's deterministic
        # website-wide sequence while still overlapping expensive browser/network work.
        commit_wait_announced = False
        while not self.stop_event.is_set() and not self.store.commit_turn_ready(run_id, int(item["ordinal"])):
            current_run = self.store.run_snapshot(run_id)
            if not current_run or current_run.get("state") == "STOPPED":
                return {"health": "SKIPPED", "note": "RUN_STOPPED_BEFORE_CANONICALIZE"}
            self._diag(phase="WAITING_COMMIT_ORDER", waitingReason="Earlier queue ordinal is still being certified")
            if not commit_wait_announced:
                try:
                    self._write("set WAITING_COMMIT_ORDER phase", "queue_phase", run_id, item["ordinal"], "WAITING_COMMIT_ORDER", "Earlier queue ordinal is still being certified", run_id=run_id, ordinal=int(item["ordinal"]), event_key=event_key)
                    commit_wait_announced = True
                except AuditRunReplaced:
                    return {"health": "SKIPPED", "note": "RUN_REPLACED_BEFORE_CANONICALIZE"}
            time.sleep(0.5)
        if self.stop_event.is_set():
            return {"health": "SKIPPED", "note": "WORKER_STOPPED_BEFORE_CANONICALIZE"}
        self._diag(waitingReason="")

        self._db_op("canonicalize shared event-media package")
        self._write("set CANONICALIZE phase", "queue_phase", run_id, item["ordinal"], "CANONICALIZE", run_id=run_id, ordinal=int(item["ordinal"]), event_key=event_key)
        self._db_recovered()
        self._diag(phase="CANONICALIZE")
        package = self._write(
            "canonicalize shared event-media package", "canonicalize",
            run_id, item, selected, health, rehydration_state, rehydration_reason,
            run_id=run_id, ordinal=int(item["ordinal"]), event_key=event_key,
            pending_phase="CANONICAL_PACKAGE_WAITING_DB",
            pending_note="Canonical package is ready; waiting for serialized DB writer"
        )
        self._db_recovered()
        note = (
            f"canonical package: green={bool(selected['green'])} "
            f"purple={bool(selected['extended'])} gold={bool(selected['gold'])} "
            f"blue={len(selected['blue'])} • productionMedia={self.snapshot().get('productionMediaCount',0)} "
            f"productionPlayable={self.snapshot().get('productionPlayableCount',0)}"
        )
        return {"health": health, "note": note, "package": package}


class MediaRepairEngine(threading.Thread):
    """Persistent exception-set repair worker, separate from the fast canonical audit."""
    daemon = True

    def __init__(self, store, db_writer):
        super().__init__(name="canonical-media-repair-engine")
        self.store=store
        self.db_writer=db_writer
        self.stop_event=threading.Event()
        self.probe=BrowserProbe()
        self.lock=threading.RLock()
        self.current={}
        self.last_error=''
        self.trace=deque(maxlen=100)
        self.last_seed_at=0.0
        self._lease = None
        self.last_youtube_index_refresh_at=0.0
        self.stats={"jobsAttempted":0,"newCandidates":0,"candidatesCertified":0,"candidatesCorroborated":0,"gamesRepaired":0,"discoveryExhausted":0,
                    "providerPassesReused":0,"cooldownsRestored":0,"pressureDeferrals":0,
                    "sourceAttempts":0,"sourceResults":0,"sourceNew":0,"sourceDuplicates":0,"sourceRejected":0,"sourceEligibleKnown":0,
                    "knownCandidatesEligible":0,"knownTransportRefreshes":0,
                    "salvageCandidatesConsidered":0,"salvageCandidatesSelected":0,"salvageCertified":0,
                    "salvagePromotions":0,"salvageClosedHealthy":0,"salvageTransportRefreshes":0,"salvageTransportRecovered":0,"salvageTransportPersisted":0,
                    "salvageHardRejected":0,"salvageTransportMissing":0,"salvageTargetSkipped":0,
                    "localCatalogCandidates":0,"registeredProviderNew":0,"youtubeIndexCandidates":0,
                    "youtubeIndexedVideos":0,"youtubeFallbackSearches":0,"youtubeSearchQuotaBlocks":0,"cooldownPreserved":0}
        self.youtube=YouTubeGateway(user_agent=f"SportsBigBoard-MediaRepair/{APP_VERSION}-{AUDIT_GENERATION}",state_file=STATE_DIR/"cache"/"media-repair-youtube-state.json")

    def stop(self):
        self.stop_event.set(); self.probe.close()

    def _trace(self, level, message, **details):
        row={"at":_now(),"level":str(level or 'INFO').upper(),"message":str(message or '')[:1000]}
        if details: row['details']=details
        with self.lock: self.trace.append(row)

    def snapshot(self):
        with self.lock:
            cur=dict(self.current); stats=dict(self.stats); trace=list(self.trace)[-50:]
        return {"alive":self.is_alive(),"enabled":REPAIR_ENABLED,"current":cur,"lastError":self.last_error,"stats":stats,"trace":trace}

    def _set(self, **patch):
        with self.lock:
            self.current.update(patch)
            self.current['updatedAt']=_now()

    def _write(self, operation, method_name, *args, event_key='', **kwargs):
        # Long browser/playlist jobs renew between stages. Never resume writes
        # after another owner has reclaimed the event.
        if self._lease and _now() >= self._renew_at:
            if not self.db_writer.submit('renew repair lease', 'renew_repair_claim', self._lease,
                                         event_key=self._lease['canonical_event_key'], lane=99):
                raise RuntimeError('Repair lease expired')
            self._renew_at = _now() + REPAIR_LEASE_SECONDS / 3
        self._set(dbOperation=operation)
        return self.db_writer.submit(operation, method_name, *args, run_id=0, ordinal=0, event_key=event_key, lane=99, **kwargs)

    @staticmethod
    def _candidate_score(asset, target='ANY'):
        tier=str(asset.get('tier') or 'blue')
        provider=str(asset.get('provider') or '').upper()
        score={"green":100,"extended":95,"gold":70,"blue":40}.get(tier,20)
        if target=='PREFERRED' and tier not in {'green','extended'}: score-=100
        if any(x in provider for x in ('MLB','NFL','NBA','NHL','MLS','US OPEN','USOPEN','ATP','WTA','TEAM','CLUB')): score+=20
        if 'YOUTUBE' in provider: score+=15
        if 'ESPN' in provider: score+=12
        score+=min(15,int(float(asset.get('associationConfidence') or 0)*15))
        score+=min(10,int(float(asset.get('durationSeconds') or 0)/90))
        return score

    @staticmethod
    def _repair_transport_signature(asset):
        """Identity of the browser-facing transport for refresh-aware recertification."""
        asset=asset or {}
        return (
            str(asset.get('url') or ''),
            str(asset.get('youtubeId') or ''),
            str(asset.get('provider') or ''),
            str(asset.get('tier') or ''),
        )

    def _repair_plan_snapshot(self, job):
        """Read current production media without invoking fresh discovery."""
        context=self.store.repair_event_context(job['canonical_event_key'])
        if not context:
            return {"ok":False,"plan":{},"reason":"EVENT_NOT_FOUND","candidates":[]}
        league=str(context.get('league') or '').upper()
        query=urlencode({'date':context.get('event_date') or '', 'league':league, 'eventId':context.get('event_id') or ''})
        req=Request(MAIN_API+'/api/history/event/media?'+query,headers={"User-Agent":f"SportsBigBoard-MediaRepair/{APP_VERSION}-{AUDIT_GENERATION}"})
        try:
            with urlopen(req,timeout=min(15,DISCOVERY_HTTP_TIMEOUT_SECONDS)) as resp:
                payload=json.loads(resp.read().decode('utf-8'))
            payload=payload if isinstance(payload,dict) else {}
            plan=payload.get('plan') if isinstance(payload.get('plan'),dict) else {}
            rows=[]; seen=set()
            for raw in list(plan.get('media') or [])+list(plan.get('playable') or []):
                candidate=CanonicalAuditWorker._plan_candidate(raw)
                if not candidate: continue
                identity=(str(candidate.get('assetKey') or ''),str(candidate.get('provider') or ''),str(candidate.get('providerMediaId') or ''))
                if identity in seen: continue
                seen.add(identity); rows.append(candidate)
            return {"ok":bool(payload.get('ok',True)),"plan":plan,"reason":str(payload.get('error') or ''),"candidates":rows}
        except HTTPError as exc:
            try: payload=json.loads(exc.read().decode('utf-8'))
            except Exception: payload={}
            raw=str((payload if isinstance(payload,dict) else {}).get('error') or f'HTTP_{exc.code}')
            if raw in {'BAD_HISTORY_EVENT','HISTORY_EVENT_NOT_FOUND'} and _special_event_league(league):
                raw='ENDPOINT_UNSUPPORTED_SPECIAL_EVENT'
            return {"ok":False,"plan":{},"reason":raw,"candidates":[]}
        except Exception as exc:
            return {"ok":False,"plan":{},"reason":f'PRODUCTION_PLAN_TRANSPORT_{type(exc).__name__.upper()}',"message":str(exc),"candidates":[]}

    @staticmethod
    def _salvage_identity(asset):
        provider=_search_norm((asset or {}).get('provider') or '')
        media_id=str((asset or {}).get('providerMediaId') or '').strip()
        return (provider,media_id) if provider and media_id else None

    def _merge_salvage_transport(self, known_assets, plan_assets):
        """Overlay current browser transport onto an existing known identity."""
        by_key={str(a.get('assetKey') or ''):a for a in plan_assets if a.get('assetKey')}
        by_identity={self._salvage_identity(a):a for a in plan_assets if self._salvage_identity(a)}
        merged=[]; changed=[]; recovered=[]; matched=0
        for original in list(known_assets or []):
            asset=dict(original); key=str(asset.get('assetKey') or '')
            fresh=by_key.get(key)
            if fresh is None:
                ident=self._salvage_identity(asset)
                fresh=by_identity.get(ident) if ident else None
            if fresh:
                matched+=1
                before=self._repair_transport_signature(asset)
                had_transport=bool(asset.get('url') or asset.get('youtubeId'))
                for field in ('url','youtubeId','provider','providerMediaId','title','tier','durationSeconds','validationState'):
                    value=fresh.get(field)
                    if value not in (None,'',0): asset[field]=value
                if isinstance(fresh.get('item'),dict):
                    combined=dict(asset.get('item') or {}); combined.update(fresh.get('item') or {}); asset['item']=combined
                after=self._repair_transport_signature(asset)
                if before!=after:
                    changed.append(key); asset['_salvageTransportRefreshed']=True
                if not had_transport and bool(asset.get('url') or asset.get('youtubeId')):
                    recovered.append(key)
            merged.append(asset)
        return merged,{"planCandidates":len(plan_assets),"matched":matched,"transportChanged":len(changed),"transportRecovered":len(recovered),"changedKeys":changed[:20],"recoveredKeys":recovered[:20]}

    def _salvage_classification(self, asset, now=None):
        now=_now() if now is None else float(now)
        runtime=str(asset.get('runtimeState') or '').upper()
        assoc=str(asset.get('associationState') or '').upper()
        failure=str(asset.get('runtimeFailureReason') or '')
        failure_at=float(asset.get('runtimeFailureAt') or 0)
        success_at=float(asset.get('runtimeSuccessAt') or 0)
        if runtime=='PLAYED' and success_at>0:
            return ('RECENT_PLAYED' if success_at>=now-PLAYABLE_EVIDENCE_FRESH_SECONDS else 'STALE_PLAYED',600)
        if runtime=='FAILED':
            if _transient_media_failure_reason(failure): return ('TRANSIENT_FAILURE',560)
            if _infra_failure_reason(failure): return ('INFRA_FAILURE',550)
            if not failure_at or failure_at<=now-REPAIR_SALVAGE_STALE_SECONDS: return ('STALE_NONHARD_FAILURE',500)
            return ('NONHARD_FAILURE',450)
        if runtime in {'','UNKNOWN','UNTESTED','UNVERIFIED','ASSIGNED','INCONCLUSIVE'}:
            return ('UNVERIFIED_KNOWN',520)
        if assoc=='QUARANTINED': return ('NONHARD_QUARANTINE',480)
        return ('KNOWN_REVALIDATION',400)

    def _salvage_known_candidates(self, job, assets, target, tested):
        """Revalidate known media before spending fresh-discovery budget."""
        plan=self._repair_plan_snapshot(job)
        merged,transport=self._merge_salvage_transport(assets,list(plan.get('candidates') or []))
        refreshed=[a for a in merged if a.get('_salvageTransportRefreshed')]
        if refreshed:
            persisted=self._write(
                'persist salvage transport refresh','refresh_repair_known_transport',
                str(job['canonical_event_key']),refreshed,event_key=str(job['canonical_event_key'])
            )
            transport['persisted']=int(persisted or 0)
            self.stats['salvageTransportPersisted']+=int(persisted or 0)
        self.stats['salvageTransportRefreshes']+=int(transport.get('transportChanged') or 0)
        self.stats['salvageTransportRecovered']+=int(transport.get('transportRecovered') or 0)
        self.stats['knownTransportRefreshes']+=int(transport.get('transportChanged') or 0)
        self._record_stage(
            job,'KNOWN_TRANSPORT_REFRESH',provider='PRODUCTION_PLAYBACK_PLAN',
            results=int(transport.get('planCandidates') or 0),new=0,duplicates=int(transport.get('matched') or 0),
            rejected=max(0,int(transport.get('planCandidates') or 0)-int(transport.get('matched') or 0)),
            details={**transport,'ok':bool(plan.get('ok')),'reason':str(plan.get('reason') or '')},
        )

        target=str(target or 'ANY').upper(); now=_now(); ranked=[]
        counts={}; hard=0; missing=0; target_skipped=0; already_tested=0
        for asset in merged:
            key=str(asset.get('assetKey') or '')
            if not key: continue
            if key in tested:
                already_tested+=1; continue
            tier=str(asset.get('tier') or 'blue').lower()
            if target=='PREFERRED' and tier not in {'green','extended'}:
                target_skipped+=1; continue
            failure=str(asset.get('runtimeFailureReason') or '')
            runtime=str(asset.get('runtimeState') or '').upper()
            assoc=str(asset.get('associationState') or '').upper()
            if (runtime=='FAILED' or assoc=='QUARANTINED') and _hard_media_failure_reason(failure):
                hard+=1; continue
            if not str(asset.get('url') or '') and not str(asset.get('youtubeId') or ''):
                missing+=1; continue
            label,bonus=self._salvage_classification(asset,now)
            counts[label]=counts.get(label,0)+1
            ranked.append((bonus+self._candidate_score(asset,target),asset))
        ranked.sort(key=lambda row:(-row[0],str(row[1].get('assetKey') or '')))
        candidates=[asset for _,asset in ranked[:REPAIR_SALVAGE_CANDIDATE_LIMIT]]
        self.stats['salvageCandidatesConsidered']+=len(merged)
        self.stats['salvageCandidatesSelected']+=len(candidates)
        self.stats['salvageHardRejected']+=hard
        self.stats['salvageTransportMissing']+=missing
        self.stats['salvageTargetSkipped']+=target_skipped
        self.stats['knownCandidatesEligible']+=len(candidates)
        self._record_stage(
            job,'KNOWN_CANDIDATE_SALVAGE',provider='EVENT_CATALOG',results=len(merged),new=0,duplicates=len(merged),
            rejected=hard+missing+target_skipped,eligible_known=len(candidates),
            details={"classification":counts,"selected":len(candidates),"limit":REPAIR_SALVAGE_CANDIDATE_LIMIT,
                     "hardRejected":hard,"transportMissing":missing,"targetSkipped":target_skipped,"alreadyTested":already_tested,
                     "productionPlanOk":bool(plan.get('ok')),"productionPlanReason":str(plan.get('reason') or ''),**transport},
        )
        if not candidates:
            return None,merged
        before_cert=int(self.stats.get('candidatesCertified') or 0)
        promoted=self._certify_candidates(
            job,candidates,target,'R21 known-candidate salvage/revalidation',
            tested=tested,phase='SALVAGE_KNOWN_CANDIDATE'
        )
        certified=max(0,int(self.stats.get('candidatesCertified') or 0)-before_cert)
        self.stats['salvageCertified']+=certified
        if promoted:
            self.stats['salvagePromotions']+=1
            if str(promoted.get('health') or '').upper()=='HEALTHY': self.stats['salvageClosedHealthy']+=1
            self._trace(
                'INFO','Known Candidate Salvage promoted media before fresh discovery',
                event=job['canonical_event_key'],health=promoted.get('health'),assetKey=promoted.get('assetKey'),
                tier=promoted.get('tier'),certified=certified,
            )
        return promoted,merged

    def _eligible_known_candidates(self, assets, target='ANY', tested=None):
        """Return known event media worth independently recertifying for this repair target.

        Known is not synonymous with duplicate: a soft-failed, inconclusive,
        superseded, or previously discovered asset can still be the correct repair.
        Definitive hard failures remain excluded.
        """
        target=str(target or 'ANY').upper(); tested=tested if tested is not None else set()
        eligible=[]; hard_rejected=0; target_skipped=0; transport_missing=0; already_tested=0
        for asset in list(assets or []):
            key=str(asset.get('assetKey') or '')
            if not key: continue
            if key in tested:
                already_tested+=1; continue
            tier=str(asset.get('tier') or 'blue').lower()
            if target=='PREFERRED' and tier not in {'green','extended'}:
                target_skipped+=1; continue
            failure=str(asset.get('runtimeFailureReason') or '')
            assoc=str(asset.get('associationState') or '').upper()
            runtime=str(asset.get('runtimeState') or '').upper()
            if (assoc=='QUARANTINED' or runtime=='FAILED') and _hard_media_failure_reason(failure):
                hard_rejected+=1; continue
            if not str(asset.get('url') or '') and not str(asset.get('youtubeId') or ''):
                transport_missing+=1; continue
            eligible.append(asset)
        eligible.sort(key=lambda a:(-self._candidate_score(a,target),str(a.get('assetKey') or '')))
        return eligible[:REPAIR_KNOWN_CANDIDATE_LIMIT], {
            'hardRejected':hard_rejected,'targetSkipped':target_skipped,
            'transportMissing':transport_missing,'alreadyTested':already_tested,
            'eligibleKnown':len(eligible),
        }

    def _probe(self, job, asset, phase='CERTIFYING'):
        repair_id=int(job['id']); event_key=str(job['canonical_event_key']); source_run=int(job.get('source_audit_run_id') or 0)
        # Match the canonical audit's evidence policy: a recent independent PLAYED
        # success is durable positive evidence. A later transient headless timeout
        # may be recorded, but it cannot erase that success or prevent repair from
        # using the asset. Hard failures still override immediately.
        was_recent_playable=_recent_playable(asset)
        prior_success_at=float(asset.get('runtimeSuccessAt') or 0)
        last=None
        for attempt in range(1,REPAIR_CERT_ATTEMPTS+1):
            if self.stop_event.is_set(): return {"ok":False,"infra":True,"reason":"REPAIR_STOPPED"}
            self._set(phase=phase,assetKey=asset.get('assetKey') or '',assetTitle=asset.get('title') or '',provider=asset.get('provider') or '',tier=str(asset.get('tier') or '').upper(),certAttempt=attempt,certMax=REPAIR_CERT_ATTEMPTS)
            if attempt>1:
                self.probe.close(); time.sleep(random.uniform(1.0,2.5))
            try:
                result=self.probe.probe(asset)
            except Exception as exc:
                result=_infra_result_from_exception(exc)
            last=result
            try:
                # Keep raw browser evidence unified with normal audit certification.
                # record_probe itself preserves recent PLAYED state across soft/infra negatives.
                self._write('repair persist playback evidence','record_probe',source_run,event_key,asset,attempt,result,getattr(self.probe,'browser',''),event_key=event_key)
                self._write('repair persist candidate certification','record_repair_candidate',repair_id,event_key,asset,result,event_key=event_key)
            except sqlite3.OperationalError as exc:
                if _is_db_locked(exc):
                    self._set(phase='WAITING_DATABASE_LOCK',lastResult=f'{type(exc).__name__}: {exc}')
                    time.sleep(DB_LOCK_RETRY_SECONDS)
                    continue
                raise
            reason=str(result.get('reason') or '')
            self._set(lastResult=reason or ('PLAYING_TIME_ADVANCED' if result.get('ok') else 'UNKNOWN'))
            if result.get('ok'):
                self.stats['candidatesCertified']+=1
                self._trace('INFO','Repair candidate certified by fresh playback advancement',event=event_key,asset=asset.get('assetKey'),tier=asset.get('tier'),provider=asset.get('provider'))
                return result
            if result.get('hard') or _hard_media_failure_reason(reason):
                self._trace('WARN','Repair candidate hard-failed',event=event_key,asset=asset.get('assetKey'),reason=reason)
                return result
            # Soft/infra retries use a fresh browser session.

        # R20 evidence symmetry: if this asset had fresh PLAYED evidence before the
        # repair attempt and every new observation was only transient, certify the
        # repair candidate from the retained positive evidence. Do NOT call record_probe
        # with this synthetic success; that would incorrectly claim a fresh playback.
        # The raw soft observations remain stored, while runtime_state stays PLAYED.
        last=last or {"ok":False,"infra":True,"reason":"EMPTY_REPAIR_PROBE_RESULT"}
        last_reason=str(last.get('reason') or '')
        if (
            was_recent_playable
            and not last.get('hard')
            and not _hard_media_failure_reason(last_reason)
            and (_transient_media_failure_reason(last_reason) or last.get('infra') or _infra_failure_reason(last_reason))
        ):
            retained={
                "ok":True,"hard":False,"infra":False,
                "reason":"RECENT_PLAYBACK_RETAINED_REPAIR",
                "corroborated":True,"corroboration":"RECENT_PLAYED_EVIDENCE",
                "currentProbeReason":last_reason,
                "priorRuntimeSuccessAt":prior_success_at,
                "startupMs":float(last.get('startupMs') or 0),
                "currentTimeDelta":float(last.get('currentTimeDelta') or 0),
            }
            self._write('repair persist retained-playable certification','record_repair_candidate',repair_id,event_key,asset,retained,event_key=event_key)
            self.stats['candidatesCertified']+=1; self.stats['candidatesCorroborated']+=1
            self._set(lastResult=f"RECENT_PLAYBACK_RETAINED_REPAIR • current={last_reason or 'TRANSIENT'}")
            self._trace('WARN','Repair candidate certified from retained recent PLAYED evidence after transient probe',
                        event=event_key,asset=asset.get('assetKey'),tier=asset.get('tier'),provider=asset.get('provider'),
                        currentProbeReason=last_reason,priorRuntimeSuccessAt=prior_success_at)
            return retained
        return last

    @staticmethod
    def _promotion_evidence(base_reason, result):
        base=str(base_reason or 'Repair Engine playback certification')
        if result and result.get('corroborated'):
            return f"{base}; retained recent PLAYED evidence after transient {result.get('currentProbeReason') or 'probe failure'}"
        return base

    def _promote(self, job, asset, reason=''):
        result=self._write('promote certified repair into canonical database','promote_repaired_candidate',int(job['id']),str(job['canonical_event_key']),asset,int(job.get('source_audit_run_id') or 0),reason,event_key=str(job['canonical_event_key']))
        self.stats['gamesRepaired']+=1
        self._set(phase='REPAIRED',lastResult=f"{result['health']} • {result['tier']} • {result['assetKey']}")
        self._trace('INFO','Repair promoted into shared canonical database',event=job['canonical_event_key'],**result)
        # Publish live worker progress immediately. Aggregate inventory is sampled
        # on the normal cache timer instead of rescanning twice per promotion.
        return result

    @staticmethod
    def _event_terms(context):
        event=context.get('event') or {}
        def side_terms(side):
            values=[]
            raw=event.get(side)
            values.append(_team_name(event,side))
            if isinstance(raw,dict):
                for k in ('displayName','name','shortName','abbreviation','slug'):
                    if raw.get(k): values.append(str(raw.get(k)))
                aliases=raw.get('aliases') or []
                if isinstance(aliases,list): values.extend(str(x) for x in aliases if x)
            norms=[]
            stop={'the','fc','cf','club','team','united','city','state','university','college'}
            for value in values:
                n=_search_norm(value)
                if not n: continue
                if n not in norms: norms.append(n)
                parts=n.split()
                if parts:
                    last=parts[-1]
                    if len(last)>=3 and last not in stop and last not in norms: norms.append(last)
                    if len(parts)>=2:
                        tail=' '.join(parts[-2:])
                        if len(tail)>=5 and tail not in norms: norms.append(tail)
            return sorted(norms,key=lambda x:(-len(x),x))
        return side_terms('away'),side_terms('home')

    @staticmethod
    def _event_date_window(context, before_days=2, after_days=3):
        try:
            d=datetime.fromisoformat(str(context.get('event_date') or '')[:10]).date()
        except Exception:
            d=datetime.now(timezone.utc).date()
        a=datetime(d.year,d.month,d.day,tzinfo=timezone.utc)-timedelta(days=before_days)
        b=datetime(d.year,d.month,d.day,tzinfo=timezone.utc)+timedelta(days=after_days+1)-timedelta(seconds=1)
        return a,b

    def _match_candidate(self, context, title='', description='', published_at='', *, strict_date=True):
        adjustment=0.0
        if published_at:
            try:
                pd=datetime.fromisoformat(str(published_at).replace('Z','+00:00')).date()
                ed=datetime.fromisoformat(str(context.get('event_date') or '')[:10]).date()
                delta=(pd-ed).days
                if delta in (0,1): adjustment=.06
                elif delta==2: adjustment=.02
                elif strict_date: return 0.0
            except (ValueError, TypeError):
                if strict_date: adjustment=-.04
        # Each worker handles a single game at a time. The uploads index can
        # return 500 candidates for that same immutable event context.
        if getattr(self, '_matched_context', None) is not context:
            self._matched_terms=self._event_terms(context)
            self._matched_context=context
        away_terms,home_terms=self._matched_terms
        text=_search_norm((title or '')+' '+(description or ''))
        if not text or not away_terms or not home_terms: return 0.0
        # _search_norm converts every separator to one space and _event_terms
        # sorts longest first. Padded literal matching retains word boundaries.
        padded=' '+text+' '
        def matched(terms):
            return next((len(t) for t in terms if t and ' '+t+' ' in padded),0)
        am=matched(away_terms); hm=matched(home_terms)
        if not am or not hm: return 0.0
        score=.72+min(.10,am/200)+min(.10,hm/200)
        low=text
        if any(x in low for x in ('full game highlights','extended highlights','game highlights','highlights','recap')): score+=.06
        return max(0.0,min(.99,score+adjustment))

    def _record_stage(self, job, stage, *, provider='', query='', results=0, new=0, duplicates=0, rejected=0, eligible_known=0,
                      quota_blocked=False, retry_at=0, details=None):
        self.stats['sourceAttempts']+=1
        self.stats['sourceResults']+=int(results or 0); self.stats['sourceNew']+=int(new or 0)
        self.stats['sourceDuplicates']+=int(duplicates or 0); self.stats['sourceRejected']+=int(rejected or 0)
        self.stats['sourceEligibleKnown']+=int(eligible_known or 0)
        stage_details=dict(details or {})
        if eligible_known: stage_details['eligibleKnown']=int(eligible_known)
        self._write('record repair source attempt','record_repair_source_attempt',int(job['id']),str(job['canonical_event_key']),stage,
                    provider=provider,query=query,result_count=results,new_count=new,duplicate_count=duplicates,rejected_count=rejected,
                    quota_blocked=quota_blocked,retry_at=retry_at,details=stage_details,event_key=str(job['canonical_event_key']))
        stage_line=f"{stage}: {results} results • {new} new • {duplicates} known"
        if eligible_known: stage_line+=f" • {eligible_known} eligible known"
        stage_line+=f" • {rejected} rejected"
        self._set(stage=stage,stageResult=stage_line,stageRetryAt=float(retry_at or 0))
        self._trace('WARN' if quota_blocked else 'INFO',stage_line,event=job['canonical_event_key'],provider=provider,quotaBlocked=bool(quota_blocked),retryAt=retry_at)

    def _deep_catalog_candidates(self, job, known):
        context=self.store.repair_event_context(job['canonical_event_key'])
        if not context: return []
        away_terms,home_terms=self._event_terms(context)
        rows=self.store.repair_catalog_search(away_terms,home_terms,context['event_date'],REPAIR_LOCAL_CATALOG_LIMIT)
        accepted=[]; rejected=0; duplicates=0
        for asset in rows:
            key=str(asset.get('assetKey') or '')
            if not key or key in known: duplicates+=1; continue
            failure=str(asset.get('runtimeFailureReason') or '')
            if str(asset.get('runtimeState') or '').upper()=='FAILED' and _hard_media_failure_reason(failure): rejected+=1; continue
            conf=self._match_candidate(context,asset.get('title') or '',str((asset.get('item') or {}).get('description') or ''),asset.get('publishedAt') or '',strict_date=True)
            if conf<.88: rejected+=1; continue
            asset=dict(asset); asset['repairConfidence']=conf; accepted.append(asset)
        accepted.sort(key=lambda a:(-float(a.get('repairConfidence') or 0),-self._candidate_score(a,str(job.get('target') or 'ANY').upper()),str(a.get('assetKey'))))
        if accepted:
            self._write('associate deep-catalog repair candidates','associate_existing_repair_candidates',int(job['id']),str(job['canonical_event_key']),accepted[:REPAIR_CANDIDATE_LIMIT],source='R20_LOCAL_CATALOG',event_key=str(job['canonical_event_key']))
            self.stats['localCatalogCandidates']+=len(accepted[:REPAIR_CANDIDATE_LIMIT]); self.stats['newCandidates']+=len(accepted[:REPAIR_CANDIDATE_LIMIT])
        self._record_stage(job,'LOCAL_CATALOG',provider='CATALOG',results=len(rows),new=len(accepted),duplicates=duplicates,rejected=rejected)
        return accepted[:REPAIR_CANDIDATE_LIMIT]

    def _refresh_youtube_index_if_needed(self, force=False):
        if not REPAIR_YOUTUBE_INDEX_ENABLED: return {"ok":False,"reason":"DISABLED","indexed":0}
        now=_now(); last=max(self.last_youtube_index_refresh_at,self.store.repair_youtube_index_last_refresh())
        if not force and last and now-last<REPAIR_YOUTUBE_INDEX_REFRESH_SECONDS:
            return {"ok":True,"reason":"FRESH","indexed":0,"lastRefreshAt":last}
        key=get_secret('YOUTUBE_API_KEY',APP_ROOT)
        if not key: return {"ok":False,"reason":"YOUTUBE_API_KEY_MISSING","indexed":0}
        channels=self.store.trusted_youtube_channels(REPAIR_YOUTUBE_INDEX_CHANNELS)
        ids=[str(x.get('channel_id') or '') for x in channels if x.get('channel_id')]
        if not ids: return {"ok":False,"reason":"NO_TRUSTED_CHANNELS","indexed":0}
        self._set(phase='INDEX_OFFICIAL_YOUTUBE',stage='YOUTUBE_OFFICIAL_INDEX',lastResult=f'INDEXING {len(ids)} trusted channels')
        uploads={}; channel_names={str(x.get('channel_id')):str(x.get('channel_name') or '') for x in channels}
        try:
            for i in range(0,len(ids),50):
                params=urlencode({'part':'contentDetails,snippet','id':','.join(ids[i:i+50]),'key':key})
                payload=self.youtube.fetch_json('https://www.googleapis.com/youtube/v3/channels?'+params,timeout=15)
                for row in payload.get('items') or []:
                    cid=str(row.get('id') or ''); up=str((((row.get('contentDetails') or {}).get('relatedPlaylists') or {}).get('uploads')) or '')
                    if cid and up: uploads[cid]=up
                    if cid and (row.get('snippet') or {}).get('title'): channel_names[cid]=str((row.get('snippet') or {}).get('title'))
        except YouTubeRateLimited as exc:
            return {"ok":False,"reason":f"CHANNELS_RATE_LIMITED:{exc}","indexed":0,"retryAt":exc.retry_at}
        except Exception as exc:
            return {"ok":False,"reason":f"CHANNELS_{type(exc).__name__.upper()}","indexed":0}
        videos=[]
        for cid,playlist_id in uploads.items():
            token=''
            for _ in range(REPAIR_YOUTUBE_INDEX_PAGES):
                if self.stop_event.is_set(): break
                params={'part':'snippet,contentDetails','playlistId':playlist_id,'maxResults':50,'key':key}
                if token: params['pageToken']=token
                try:
                    payload=self.youtube.fetch_json('https://www.googleapis.com/youtube/v3/playlistItems?'+urlencode(params),timeout=15)
                except YouTubeRateLimited as exc:
                    return {"ok":False,"reason":f"PLAYLISTITEMS_RATE_LIMITED:{exc}","indexed":len(videos),"retryAt":exc.retry_at,"videos":videos}
                except Exception:
                    break
                for row in payload.get('items') or []:
                    sn=row.get('snippet') or {}; cd=row.get('contentDetails') or {}; vid=str(cd.get('videoId') or ((sn.get('resourceId') or {}).get('videoId')) or '')
                    if not vid: continue
                    videos.append({'videoId':vid,'channelId':cid,'channelName':channel_names.get(cid) or sn.get('videoOwnerChannelTitle') or '',
                                   'title':sn.get('title') or '','description':sn.get('description') or '',
                                   'publishedAt':cd.get('videoPublishedAt') or sn.get('publishedAt') or '', 'playlistId':playlist_id})
                token=str(payload.get('nextPageToken') or '')
                if not token: break
        indexed=self._write('persist official YouTube repair index','upsert_repair_youtube_index',videos,event_key='') if videos else 0
        self.last_youtube_index_refresh_at=now; self.stats['youtubeIndexedVideos']+=int(indexed or 0)
        self._trace('INFO','Official YouTube repair index refreshed',channels=len(uploads),videos=len(videos),indexed=indexed)
        return {"ok":True,"reason":"REFRESHED","indexed":int(indexed or 0),"channels":len(uploads)}

    def _youtube_index_candidates(self, job, known):
        context=self.store.repair_event_context(job['canonical_event_key'])
        if not context: return []
        refresh=self._refresh_youtube_index_if_needed()
        a,b=self._event_date_window(context,2,4)
        rows=self.store.repair_youtube_index_candidates(a.isoformat().replace('+00:00','Z'),b.isoformat().replace('+00:00','Z'),500)
        matched=[]; rejected=0; duplicates=0
        for row in rows:
            key='yt:'+str(row.get('video_id') or '')
            if key in known: duplicates+=1; continue
            conf=self._match_candidate(context,row.get('title') or '',row.get('description') or '',row.get('published_at') or '',strict_date=True)
            if conf<.88: rejected+=1; continue
            matched.append({"youtubeId":row.get('video_id'),"title":row.get('title') or '',"description":row.get('description') or '',
                            "publishedAt":row.get('published_at') or '',"channelId":row.get('channel_id') or '',"channelName":row.get('channel_name') or '',
                            "confidence":conf,"source":"OFFICIAL_YOUTUBE_INDEX"})
        matched.sort(key=lambda x:(-float(x.get('confidence') or 0),str(x.get('youtubeId'))))
        # Validate only the top exact-event matches with cheap videos.list; search.list quota is untouched.
        key=get_secret('YOUTUBE_API_KEY',APP_ROOT); out=[]
        ids=[str(x.get('youtubeId')) for x in matched[:max(REPAIR_CANDIDATE_LIMIT*2,20)] if x.get('youtubeId')]
        if key and ids:
            try:
                params=urlencode({'part':'snippet,contentDetails,status','id':','.join(ids[:50]),'key':key})
                meta=self.youtube.fetch_json('https://www.googleapis.com/youtube/v3/videos?'+params,timeout=15)
                bases={str(x.get('youtubeId')):x for x in matched}
                for row in meta.get('items') or []:
                    vid=str(row.get('id') or ''); base=bases.get(vid)
                    if not base: continue
                    status=row.get('status') or {}
                    if status.get('privacyStatus') not in (None,'public') or status.get('embeddable') is False: rejected+=1; continue
                    sn=row.get('snippet') or {}; duration=_iso8601_duration_seconds((row.get('contentDetails') or {}).get('duration'))
                    title=str(sn.get('title') or base.get('title') or ''); low=_search_norm(title)
                    if 'full game highlights' in low or 'extended highlights' in low or duration>=300: tier='extended'
                    elif ('highlight' in low or 'recap' in low) and duration>=60: tier='green'
                    else: tier='blue'
                    out.append({**base,'title':title,'durationSeconds':duration,'tier':tier,'provider':'YOUTUBE'})
            except YouTubeRateLimited as exc:
                refresh={**refresh,'metadataRetryAt':exc.retry_at}
            except Exception:
                pass
        self._record_stage(job,'OFFICIAL_YOUTUBE_INDEX',provider='YOUTUBE_PLAYLIST_INDEX',results=len(rows),new=len(out),duplicates=duplicates,rejected=rejected,details=refresh)
        if out:
            self._write('ingest indexed YouTube repair candidates','ingest_repair_youtube_candidates',int(job['id']),str(job['canonical_event_key']),out[:REPAIR_CANDIDATE_LIMIT],event_key=str(job['canonical_event_key']))
            self.stats['youtubeIndexCandidates']+=len(out[:REPAIR_CANDIDATE_LIMIT]); self.stats['newCandidates']+=len(out[:REPAIR_CANDIDATE_LIMIT])
        return out[:REPAIR_CANDIDATE_LIMIT]

    def _certify_candidates(self, job, candidates, target, reason, *, tested=None, phase='CERTIFY_REPAIR_CANDIDATE'):
        fallback=None; tested=tested if tested is not None else set()
        for asset in list(candidates or [])[:REPAIR_CANDIDATE_LIMIT]:
            key=str(asset.get('assetKey') or '')
            if key and key in tested: continue
            if target=='PREFERRED' and str(asset.get('tier') or '') not in {'green','extended'}: continue
            if key: tested.add(key)
            result=self._probe(job,asset,phase=phase)
            if not result.get('ok'): continue
            promoted=self._promote(job,asset,self._promotion_evidence(reason,result))
            if promoted.get('health')=='HEALTHY': return promoted
            fallback=promoted; target='PREFERRED'
        return fallback

    def _recertify_existing(self, job):
        assets=self.store.repair_event_assets(job['canonical_event_key'])
        candidates=[]
        for a in assets:
            state=str(a.get('associationState') or '').upper()
            failure=str(a.get('runtimeFailureReason') or '')
            if state=='QUARANTINED' and _hard_media_failure_reason(failure): continue
            if str(a.get('runtimeState') or '').upper()=='FAILED' and _hard_media_failure_reason(failure): continue
            candidates.append(a)
        candidates.sort(key=lambda a:(-self._candidate_score(a,'ANY'),str(a.get('assetKey'))))
        self._write('repair recertification phase','update_repair_job',int(job['id']),state='CERTIFYING',recertify_increment=1,details={"mode":"RECERTIFY_EXISTING","candidateCount":len(candidates)},event_key=str(job['canonical_event_key']))
        self._set(phase='RECERTIFY_EXISTING',candidateCount=len(candidates))
        for asset in candidates[:REPAIR_CANDIDATE_LIMIT]:
            result=self._probe(job,asset,phase='RECERTIFY_EXISTING')
            if result.get('ok'):
                return self._promote(job,asset,self._promotion_evidence('Independent Repair Engine recertification of existing media',result))
        # Inconclusive is not immediately destructive. After a bounded independent
        # recertification cycle, graduate it to discovery on a delayed retry.
        next_at=_now()+REPAIR_RECENT_RETRY_SECONDS
        self._write('repair schedule discovery after recertification','update_repair_job',int(job['id']),state='WAITING_RETRY',target='ANY',reason='Independent recertification found no certifiable existing media; queued for discovery',next_retry_at=next_at,event_key=str(job['canonical_event_key']))
        self._set(phase='WAITING_RETRY',lastResult='RECERTIFICATION_EXHAUSTED')
        return None

    def _discover_once(self, job, pass_number):
        context=self.store.repair_event_context(job['canonical_event_key'])
        if not context: return {"ok":False,"reason":"EVENT_NOT_FOUND"}
        body=_jdumps({"date":context['event_date'],"league":context['league'],"eventId":context['event_id'],"force":True,
                      "repairMode":True,"repairLease":job["lease_owner"],"searchDepth":"exhaustive","targetTier":job.get('target') or 'ANY'}).encode('utf-8')
        req=Request(MAIN_API+'/api/history/event/discover',data=body,method='POST',headers={"Content-Type":"application/json","User-Agent":f"SportsBigBoard-MediaRepair/{APP_VERSION}-{AUDIT_GENERATION}"})
        self._set(phase='DISCOVERY',discoveryPass=pass_number,discoveryMax=REPAIR_DISCOVERY_PASSES,lastResult='REQUESTING')
        self._trace('INFO',f"Repair discovery pass {pass_number}/{REPAIR_DISCOVERY_PASSES}",event=job['canonical_event_key'],target=job.get('target'))
        try:
            with DISCOVERY_SEMAPHORE:
                with urlopen(req,timeout=DISCOVERY_HTTP_TIMEOUT_SECONDS) as resp:
                    payload=json.loads(resp.read().decode('utf-8'))
            return {"ok":bool(payload.get('ok',True)),"payload":payload,"reason":str(payload.get('error') or '')}
        except HTTPError as exc:
            try: payload=json.loads(exc.read().decode('utf-8'))
            except Exception: payload={}
            return {"ok":False,"reason":str(payload.get('error') or f'HTTP_{exc.code}')}
        except Exception as exc:
            return {"ok":False,"reason":f"DISCOVERY_TRANSPORT_{type(exc).__name__.upper()}","infra":True,"message":str(exc)}

    def _youtube_queries(self, context):
        away=_team_name(context.get('event') or {},'away'); home=_team_name(context.get('event') or {},'home'); date=str(context.get('event_date') or '')
        if not away or not home or 'TBD' in (away+' '+home).upper(): return []
        year=date[:4]
        return [
            f"{away} vs {home} {date} highlights",
            f"{away} {home} full game highlights {year}",
            f"{away} vs {home} recap {year}",
        ][:REPAIR_YOUTUBE_QUERY_LIMIT]

    def _youtube_fallback_candidates(self, job):
        if not REPAIR_YOUTUBE_FALLBACK:
            self._record_stage(job,'GENERIC_YOUTUBE_SEARCH',provider='YOUTUBE_SEARCH',results=0,new=0,details={"reason":"FALLBACK_DISABLED"})
            return {"candidates":[],"quotaBlocked":False,"retryAt":0,"reason":"FALLBACK_DISABLED"}
        key=get_secret('YOUTUBE_API_KEY',APP_ROOT)
        if not key:
            self._trace('WARN','Direct YouTube repair fallback unavailable: YOUTUBE_API_KEY missing',event=job['canonical_event_key'])
            self._record_stage(job,'GENERIC_YOUTUBE_SEARCH',provider='YOUTUBE_SEARCH',results=0,new=0,details={"reason":"KEY_MISSING"})
            return {"candidates":[],"quotaBlocked":False,"retryAt":0,"reason":"KEY_MISSING"}
        # Already-playable games retain the local, provider, playlist and team
        # stages. Leave the shared search quota for games needing a first asset.
        if str(job.get('health') or '').upper()=='DEGRADED':
            self._record_stage(job,'GENERIC_YOUTUBE_SEARCH',provider='YOUTUBE_SEARCH',results=0,new=0,details={"reason":"DEGRADED_SEARCH_DEFERRED"})
            return {"candidates":[],"quotaBlocked":False,"retryAt":0,"reason":"DEGRADED_SEARCH_DEFERRED"}
        budget = self.youtube.budget_status()
        if budget.get('unavailable') or budget.get('cooldownSeconds') or budget.get('otherRemaining') == 0:
            retry = _now() + max(60, float(budget.get('cooldownSeconds') or 0))
            self.stats['youtubeSearchQuotaBlocks'] += 1
            self._record_stage(job,'GENERIC_YOUTUBE_SEARCH',provider='YOUTUBE_SEARCH',quota_blocked=True,
                               retry_at=retry,details={'reason':'SEARCH_BUDGET_UNAVAILABLE','searches':0})
            return {'candidates':[], 'quotaBlocked':True, 'retryAt':retry, 'reason':'SEARCH_BUDGET_UNAVAILABLE'}
        context=self.store.repair_event_context(job['canonical_event_key'])
        if not context:
            self._record_stage(job,'GENERIC_YOUTUBE_SEARCH',provider='YOUTUBE_SEARCH',results=0,new=0,details={"reason":"EVENT_NOT_FOUND"})
            return {"candidates":[],"quotaBlocked":False,"retryAt":0,"reason":"EVENT_NOT_FOUND"}
        queries=self._youtube_queries(context)
        if not queries:
            self._record_stage(job,'GENERIC_YOUTUBE_SEARCH',provider='YOUTUBE_SEARCH',results=0,new=0,details={"reason":"NO_QUERY"})
            return {"candidates":[],"quotaBlocked":False,"retryAt":0,"reason":"NO_QUERY"}
        event_date=datetime.fromisoformat(str(context['event_date'])[:10]).replace(tzinfo=timezone.utc)
        published_after=(event_date-timedelta(days=3)).isoformat().replace('+00:00','Z')
        published_before=(event_date+timedelta(days=10)).isoformat().replace('+00:00','Z')
        found={}; retry_at=0; quota_blocked=False; searches=0
        for query in queries:
            if self.stop_event.is_set(): break
            params=urlencode({'part':'snippet','type':'video','maxResults':REPAIR_YOUTUBE_RESULTS,'order':'relevance','q':query,
                              'publishedAfter':published_after,'publishedBefore':published_before,'key':key})
            try:
                self.stats['youtubeFallbackSearches']+=1; searches+=1
                payload=self.youtube.fetch_json('https://www.googleapis.com/youtube/v3/search?'+params,timeout=12)
            except YouTubeRateLimited as exc:
                retry_at=max(retry_at,float(exc.retry_at or 0)); quota_blocked=bool(exc.quota_exhausted or exc.retry_at)
                self.stats['youtubeSearchQuotaBlocks']+=1
                self._trace('WARN','YouTube repair fallback rate/quota limited',event=job['canonical_event_key'],operation=exc.operation,retryAt=exc.retry_at)
                break
            except Exception as exc:
                self._trace('WARN','YouTube repair fallback search failed',event=job['canonical_event_key'],error=f'{type(exc).__name__}: {exc}')
                continue
            for row in payload.get('items') or []:
                vid=str(((row.get('id') or {}).get('videoId')) or '')
                sn=row.get('snippet') or {}
                if not vid: continue
                conf=self._match_candidate(context,sn.get('title') or '',sn.get('description') or '',sn.get('publishedAt') or '',strict_date=True)
                if conf<.88: continue
                found[vid]={'youtubeId':vid,'title':sn.get('title') or '', 'description':sn.get('description') or '',
                            'publishedAt':sn.get('publishedAt') or '', 'channelId':sn.get('channelId') or '', 'channelName':sn.get('channelTitle') or '',
                            'query':query,'confidence':conf}
        if not found:
            self._record_stage(job,'GENERIC_YOUTUBE_SEARCH',provider='YOUTUBE_SEARCH',query=' | '.join(queries),results=0,new=0,
                               quota_blocked=quota_blocked,retry_at=retry_at,details={"searches":searches})
            return {"candidates":[],"quotaBlocked":quota_blocked,"retryAt":retry_at,"reason":"NO_RESULTS"}
        ids=list(found)[:50]
        try:
            params=urlencode({'part':'snippet,contentDetails,status','id':','.join(ids),'key':key})
            meta=self.youtube.fetch_json('https://www.googleapis.com/youtube/v3/videos?'+params,timeout=12)
        except YouTubeRateLimited as exc:
            retry_at=max(retry_at,float(exc.retry_at or 0)); quota_blocked=True
            self._record_stage(job,'GENERIC_YOUTUBE_SEARCH',provider='YOUTUBE_SEARCH',query=' | '.join(queries),results=len(found),new=0,
                               quota_blocked=True,retry_at=retry_at,details={"metadataBlocked":True})
            return {"candidates":[],"quotaBlocked":True,"retryAt":retry_at,"reason":"METADATA_RATE_LIMITED"}
        except Exception as exc:
            self._record_stage(job,'GENERIC_YOUTUBE_SEARCH',provider='YOUTUBE_SEARCH',query=' | '.join(queries),results=len(found),new=0,rejected=len(found),details={"error":str(exc)})
            return {"candidates":[],"quotaBlocked":False,"retryAt":0,"reason":"METADATA_FAILED"}
        out=[]; rejected=0
        for row in meta.get('items') or []:
            vid=str(row.get('id') or ''); base=found.get(vid)
            if not base: continue
            status=row.get('status') or {}
            if status.get('privacyStatus') not in (None,'public') or status.get('embeddable') is False: rejected+=1; continue
            sn=row.get('snippet') or {}; duration=_iso8601_duration_seconds((row.get('contentDetails') or {}).get('duration'))
            title=str(sn.get('title') or base.get('title') or ''); low=_search_norm(title)
            if 'full game highlights' in low or 'extended highlights' in low or duration>=300: tier='extended'
            elif ('highlight' in low or 'recap' in low) and duration>=60: tier='green'
            else: tier='blue'
            out.append({**base,'title':title,'publishedAt':sn.get('publishedAt') or base.get('publishedAt') or '',
                        'channelId':sn.get('channelId') or base.get('channelId') or '', 'channelName':sn.get('channelTitle') or base.get('channelName') or '',
                        'durationSeconds':duration,'tier':tier,'provider':'YOUTUBE'})
        out.sort(key=lambda a:(-self._candidate_score(a,str(job.get('target') or 'ANY').upper()),-float(a.get('confidence') or 0),str(a.get('youtubeId'))))
        self._record_stage(job,'GENERIC_YOUTUBE_SEARCH',provider='YOUTUBE_SEARCH',query=' | '.join(queries),results=len(found),new=len(out),rejected=rejected,
                           quota_blocked=quota_blocked,retry_at=retry_at,details={"searches":searches})
        self._trace('INFO','Direct YouTube repair fallback produced candidates',event=job['canonical_event_key'],count=len(out),queries=len(queries))
        return {"candidates":out[:REPAIR_CANDIDATE_LIMIT],"quotaBlocked":quota_blocked,"retryAt":retry_at,"reason":"OK"}

    def _repair_by_discovery(self, job):
        event_key=str(job['canonical_event_key']); target=str(job.get('target') or 'ANY').upper()
        before=self.store.repair_event_assets(event_key); known={str(a.get('assetKey') or '') for a in before if a.get('assetKey')}
        tested=set(); transport_before={str(a.get('assetKey') or ''):self._repair_transport_signature(a) for a in before if a.get('assetKey')}
        self._write('repair staged search phase','update_repair_job',int(job['id']),state='SEARCHING',before_asset_count=len(before),
                    details={"strategy":"R21_KNOWN_CANDIDATE_SALVAGE","knownAssets":len(before),"target":target},event_key=event_key)
        fallback=None; total_new=[]

        # R21 Stage -2/-1: salvage known media before any fresh discovery. Refresh
        # browser-facing transport from the production playback plan, persist it on
        # the existing identity, then independently revalidate stale/transient/
        # unverified candidates. Definitive hard failures remain terminal.
        promoted,before=self._salvage_known_candidates(job,before,target,tested)
        known={str(a.get('assetKey') or '') for a in before if a.get('assetKey')}
        transport_before={str(a.get('assetKey') or ''):self._repair_transport_signature(a) for a in before if a.get('assetKey')}
        if promoted and promoted.get('health')=='HEALTHY': return promoted
        if promoted: fallback=promoted; target='PREFERRED'

        # Stage 0: forgotten/unassigned/superseded media already in our own catalog.
        local=self._deep_catalog_candidates(job,known)
        if local:
            total_new.extend(str(a.get('assetKey')) for a in local if a.get('assetKey')); known.update(total_new)
            local_keys={str(a.get('assetKey')) for a in local if a.get('assetKey')}
            promoted=self._certify_candidates(job,[a for a in self.store.repair_event_assets(event_key) if a.get('assetKey') in local_keys],target,'R20 deep local catalog recovery',tested=tested)
            if promoted and promoted.get('health')=='HEALTHY': return promoted
            if promoted: fallback=promoted; target='PREFERRED'

        # Stage 1: one real pass through registered official/provider adapters.
        context=self.store.repair_event_context(event_key)
        if 0 <= _now() - float(job.get('last_discovery_at') or 0) < REPAIR_DISCOVERY_REUSE_SECONDS:
            self.stats['providerPassesReused'] += 1
            result={'ok':True,'reason':'RECENT_PROVIDER_PASS_REUSED'}
        else:
            result=self._discover_once(job,1)
            self._write('repair record provider discovery','update_repair_job',int(job['id']),discovery_increment=1,last_error='' if result.get('ok') else result.get('reason',''),event_key=event_key)
            if result.get('ok') and REPAIR_DISCOVERY_SETTLE_SECONDS: time.sleep(REPAIR_DISCOVERY_SETTLE_SECONDS)
        after=self.store.repair_event_assets(event_key)
        provider_new=[a for a in after if a.get('assetKey') not in known]
        provider_known=max(0,len(after)-len(provider_new))
        if provider_new:
            self._write('isolate registered-provider repair candidates','mark_repair_discovered',int(job['id']),event_key,provider_new,event_key=event_key)
            self.stats['registeredProviderNew']+=len(provider_new); self.stats['newCandidates']+=len(provider_new)
            total_new.extend(str(a.get('assetKey')) for a in provider_new if a.get('assetKey'))
        self._record_stage(job,'REGISTERED_PROVIDERS',provider='SBB_DISCOVERY_ADAPTERS',results=len(after),new=len(provider_new),duplicates=provider_known,
                           details={"ok":bool(result.get('ok')),"reason":result.get('reason') or '',"payloadSummary":{k:v for k,v in (result.get('payload') or {}).items() if k in {'provider','providers','discovered','added','candidateCount'}}})
        if provider_new:
            candidates=self.store.repair_event_assets(event_key)
            promoted=self._certify_candidates(job,[a for a in candidates if a.get('assetKey') in {x.get('assetKey') for x in provider_new}],target,'R20 registered provider discovery',tested=tested)
            if promoted and promoted.get('health')=='HEALTHY': return promoted
            if promoted: fallback=promoted; target='PREFERRED'

        # A provider refresh can improve the transport of an already-known asset
        # without changing its assetKey. Allow one fresh recertification when that
        # browser-facing transport changed, and also use remaining eligible known
        # candidates that were outside the initial bounded top set.
        refreshed_keys=set()
        for asset in after:
            key=str(asset.get('assetKey') or '')
            if not key or key not in known: continue
            old_sig=transport_before.get(key)
            new_sig=self._repair_transport_signature(asset)
            if old_sig is not None and new_sig!=old_sig and key in tested:
                tested.discard(key); refreshed_keys.add(key)
        if refreshed_keys:
            self.stats['knownTransportRefreshes']+=len(refreshed_keys)
        refreshed_known,refresh_meta=self._eligible_known_candidates(after,target,tested)
        if refreshed_known:
            self.stats['knownCandidatesEligible']+=len(refreshed_known)
            self._record_stage(job,'REFRESHED_KNOWN_CANDIDATES',provider='EVENT_CATALOG',results=len(after),new=0,duplicates=provider_known,
                               rejected=int(refresh_meta.get('hardRejected') or 0)+int(refresh_meta.get('transportMissing') or 0),
                               eligible_known=len(refreshed_known),details={**refresh_meta,'transportChanged':len(refreshed_keys)})
            promoted=self._certify_candidates(job,refreshed_known,target,'R20 refreshed known-candidate recertification',tested=tested,phase='RECERTIFY_REFRESHED_KNOWN')
            if promoted and promoted.get('health')=='HEALTHY': return promoted
            if promoted: fallback=promoted; target='PREFERRED'
        transport_before={str(a.get('assetKey') or ''):self._repair_transport_signature(a) for a in after if a.get('assetKey')}
        known.update(str(a.get('assetKey')) for a in after if a.get('assetKey'))

        # Stage 2: official/trusted YouTube uploads index. Uses playlistItems.list,
        # not search.list, so current search quota exhaustion does not disable it.
        indexed=self._youtube_index_candidates(job,known)
        if indexed:
            candidate_keys={'yt:'+str(x.get('youtubeId')) for x in indexed if x.get('youtubeId')}
            total_new.extend(sorted(candidate_keys)); known.update(candidate_keys)
            candidates=[a for a in self.store.repair_event_assets(event_key) if a.get('assetKey') in candidate_keys]
            promoted=self._certify_candidates(job,candidates,target,'R20 official/trusted YouTube playlist index',tested=tested)
            if promoted and promoted.get('health')=='HEALTHY': return promoted
            if promoted: fallback=promoted; target='PREFERRED'

        # Stage 3: scarce generic search quota only for NO_MEDIA/UNPLAYABLE or a
        # later DEGRADED retry. Quota-blocked work sleeps until the gateway reset.
        if fallback:
            job=dict(job, health='DEGRADED')
        yt=self._youtube_fallback_candidates(job)
        yt_candidates=list(yt.get('candidates') or [])
        if yt_candidates:
            self._write('ingest direct YouTube repair candidates','ingest_repair_youtube_candidates',int(job['id']),event_key,yt_candidates,event_key=event_key)
            self.stats['newCandidates']+=len(yt_candidates)
            keys={'yt:'+str(x.get('youtubeId')) for x in yt_candidates if x.get('youtubeId')}; total_new.extend(sorted(keys))
            candidates=[a for a in self.store.repair_event_assets(event_key) if a.get('assetKey') in keys]
            promoted=self._certify_candidates(job,candidates,target,'R20 generic YouTube last-resort search',tested=tested)
            if promoted and promoted.get('health')=='HEALTHY': return promoted
            if promoted: fallback=promoted; target='PREFERRED'

        if fallback:
            retry=self._retry_at(job)
            self._write('repair schedule preferred upgrade','update_repair_job',int(job['id']),state='WAITING_RETRY',health='DEGRADED',target='PREFERRED',
                        priority=self.store._repair_priority('DEGRADED'),reason='Playable fallback repaired; preferred recap search remains queued',
                        next_retry_at=retry,new_asset_keys=total_new,event_key=event_key)
            return fallback

        # If generic YouTube is quota-blocked, preserve that exact reset instead of
        # repeatedly re-running the same stages before search can become available.
        quota_retry=float(yt.get('retryAt') or 0) if yt.get('quotaBlocked') else 0
        retry=max(self._retry_at(job),quota_retry)
        self.stats['discoveryExhausted']+=1
        reason='Repair ladder exhausted; YouTube search quota/cooldown active' if quota_retry else 'R19 known-candidate recovery + media-repair transport ladder exhausted without a certified candidate'
        self._write('repair schedule retry after staged discovery','update_repair_job',int(job['id']),state='WAITING_RETRY',reason=reason,
                    next_retry_at=retry,last_error='DISCOVERY_EXHAUSTED',new_asset_keys=total_new,event_key=event_key)
        self._set(phase='WAITING_RETRY',lastResult='DISCOVERY_EXHAUSTED',nextRetryAt=retry)
        return None

    @staticmethod
    def _retry_at(job):
        now = _now()
        return now + _repair_delay(job.get('event_date'),job.get('attempt_count'),now)

    def run(self):
        if not REPAIR_ENABLED:
            self._set(state='DISABLED',phase='DISABLED'); return
        while not self.stop_event.is_set():
            try:
                pressure = repair_pressure(STATE_DIR)
                limited = AUDIT_PACER.sample()
                # A single lane can still recover today's unplayable games.
                # Prefer lane 2 so the team resolver also pauses during viewing.
                viewer_lane = min(2, globals().get('REPAIR_WORKER_COUNT', 1))
                lane = getattr(self, 'worker_index', 1)
                if not pressure and limited and lane > 1:
                    pressure = 'cpu-busy'
                if pressure and (pressure != 'media-playback' or lane != viewer_lane):
                    self.stats['pressureDeferrals'] += 1
                    self._set(state='WAITING',phase='BACKPRESSURE',jobId=0,eventKey='',game='',waitingReason=pressure)
                    self.stop_event.wait(10)
                    continue
                if not self.store.repair_schema_ready():
                    self._set(state='STARTING',phase='ENSURE_REPAIR_SCHEMA')
                    self.store.ensure_repair_schema()
                if _now()-self.last_seed_at>=REPAIR_SEED_SECONDS:
                    seeded=self._write('synchronize repair queue from audit','seed_repair_queue'); self.last_seed_at=_now()
                    self.stats['cooldownsRestored'] += int(seeded.get('cooldownsRestored', 0))
                    self._trace('INFO','Repair queue synchronized with latest audit',**seeded)
                    try: STATUS_CACHE.request_refresh()
                    except Exception: pass
                job=self._write('claim next repair job','claim_repair_job')
                if not job:
                    if pressure:
                        self._set(state='WAITING',phase='BACKPRESSURE',jobId=0,eventKey='',game='',waitingReason=pressure)
                        self.stop_event.wait(10)
                        continue
                    liveness=self.store.repair_liveness()
                    availability=str(liveness.get('availabilityState') or 'EMPTY').upper()
                    if availability=='READY':
                        state='WAITING'; phase='CLAIM_RETRY'
                    elif availability=='COOLDOWN':
                        state='WAITING'; phase='COOLDOWN'
                    elif availability=='ACTIVE':
                        state='WAITING'; phase='ACTIVE_CLAIMS'
                    elif availability=='BLOCKED':
                        state='WAITING'; phase='BLOCKED'
                    else:
                        state='IDLE'; phase='IDLE'
                    self._set(state=state,phase=phase,jobId=0,eventKey='',game='',health='',target='',lastResult='',
                              queue=int(liveness.get('queue') or 0),eligibleNow=int(liveness.get('eligibleNow') or 0),
                              coolingDown=int(liveness.get('coolingDown') or 0),running=int(liveness.get('running') or 0),
                              blocked=int(liveness.get('blocked') or 0),nextEligibleAt=float(liveness.get('nextEligibleAt') or 0),
                              waitingReason=str(liveness.get('waitReason') or ''))
                    time.sleep(2.0); continue
                self.stats['jobsAttempted']+=1
                self.current={"state":"RUNNING","phase":"STARTING","jobId":int(job['id']),"eventKey":job['canonical_event_key'],"game":job['game'],"health":job['health'],"target":job['target'],"attempt":int(job['attempt_count'] or 0),"updatedAt":_now()}
                self._trace('INFO',f"Repair job #{job['id']} started: {job['game']}",health=job['health'],target=job['target'])
                self._lease = job
                self._renew_at = _now() + REPAIR_LEASE_SECONDS / 3
                try:
                    if str(job.get('target') or '').upper()=='RECERTIFY':
                        self._recertify_existing(job)
                    else:
                        self._repair_by_discovery(job)
                finally:
                    self._lease = None
                    self._write('release repair event lease','release_repair_claim',job,event_key=job['canonical_event_key'])
                if AUDIT_PACER.sample() and not pressure:
                    self.stop_event.wait(2)
            except sqlite3.OperationalError as exc:
                if _is_db_locked(exc):
                    self.last_error=f"{type(exc).__name__}: {exc}"; self._set(state='WAITING_DATABASE_LOCK',phase='WAITING_DATABASE_LOCK',lastResult=self.last_error)
                    time.sleep(DB_LOCK_RETRY_SECONDS); continue
                self.last_error=f"{type(exc).__name__}: {exc}"; traceback.print_exc(); time.sleep(3)
            except Exception as exc:
                self.last_error=f"{type(exc).__name__}: {exc}"; self._set(state='ERROR',phase='ERROR',lastResult=self.last_error)
                self._trace('ERROR','Repair engine exception',error=self.last_error); traceback.print_exc()
                time.sleep(3)


class AuditCpuPacer:
    """Shed extra repair concurrency between jobs while the VM is busy."""
    def __init__(self):
        self.lock = threading.Lock()
        self.previous = None
        self.checked = None
        self.percent = None
        self.limited = False
        self.streak = 0
        self.last_hot = 0.0

    @staticmethod
    def _ticks():
        # CPU tick deltas, excluding I/O waits and double-counted guest time.
        with open('/proc/stat') as stream:
            values = [int(x) for x in stream.readline().split()[1:9]]
        if len(values) < 5:
            raise ValueError('Missing CPU ticks')
        return sum(values), sum(values[3:5])

    def sample(self):
        with self.lock:
            now = time.monotonic()
            if self.checked is not None and now - self.checked < 5:
                return self.limited
            prior = self.previous if self.checked is not None and now - self.checked <= 45 else None
            self.checked = now
            try:
                self.previous = self._ticks()
            except (OSError, ValueError):
                self.previous = None
            if prior is None or self.previous is None or self.previous[0] <= prior[0] or self.previous[1] < prior[1]:
                # Stale counters must never leave an idle worker parked.
                self.percent, self.streak, self.limited = None, 0, False
            else:
                idle = (self.previous[1] - prior[1]) / (self.previous[0] - prior[0])
                self.percent = round(100 * max(0, 1 - idle), 1)
                if self.percent >= 85:
                    self.last_hot = now
                change = self.percent <= 75 if self.limited else self.percent >= 85
                self.streak = self.streak + 1 if change else 0
                if self.streak >= 2:
                    self.limited, self.streak = not self.limited, 0
                elif self.limited and now - self.last_hot >= 60:
                    # Re-test full capacity after one minute in the middle band.
                    self.limited, self.streak = False, 0
            return self.limited

    def snapshot(self):
        with self.lock:
            return {'cpuPercent': self.percent, 'limited': self.limited}


AUDIT_PACER = AuditCpuPacer()


class AuditStatusCache(threading.Thread):
    """Small background DB snapshot so /status itself performs zero SQLite reads."""
    daemon = True

    def __init__(self, store):
        super().__init__(name="canonical-media-audit-status-cache")
        self.store = store
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.wake_event = threading.Event()
        self.data = {"run": None, "summary": {}, "newestEligibleDate": "", "repairSummary": {}, "storageReadError": "", "updatedAt": 0.0, "lastAttemptAt": 0.0}

    def request_refresh(self):
        self.wake_event.set()

    def snapshot(self):
        with self.lock:
            data = dict(self.data)
        data["ageSeconds"] = max(0.0, round(_now() - float(data.get("updatedAt") or _now()), 1))
        return data

    def refresh(self):
        try:
            data = {
                "run": self.store.run_snapshot(),
                "summary": self.store.summary(),
                "newestEligibleDate": self.store.newest_eligible_date(),
                "repairSummary": self.store.repair_summary(),
                "storageReadError": "",
                "updatedAt": _now(),
                "lastAttemptAt": _now(),
            }
        except Exception as exc:
            with self.lock:
                data = dict(self.data)
            # Preserve updatedAt as the last GOOD snapshot time. A cache refresh
            # failure is operator telemetry, not a fresh status snapshot.
            data["storageReadError"] = f"{type(exc).__name__}: {exc}"
            data["lastAttemptAt"] = _now()
        with self.lock:
            self.data = data

    def run(self):
        self.refresh()
        while not self.stop_event.is_set():
            interval = max(10, STATUS_CACHE_REFRESH_SECONDS) if AUDIT_PACER.sample() else STATUS_CACHE_REFRESH_SECONDS
            self.wake_event.wait(interval)
            self.wake_event.clear()
            if not self.stop_event.is_set():
                self.refresh()

    def stop(self):
        self.stop_event.set(); self.wake_event.set()


STORE = AuditStore(DB_PATH)
# Startup recovery is maintenance, never a service-readiness prerequisite.  The
# audit API must be able to answer heartbeat/status even when the shared SQLite
# writer is temporarily owned by the main Sports Big Board backend.
PLAYABLE_RECOVERY = {"state":"PENDING","restoredAssets":0,"requeuedOrdinals":[]}
ALTERNATE_RECOVERY = {"state":"PENDING","restoredAssets":0,"requeuedOrdinals":[]}
RECOVERY = {"state":"PENDING","runId":0,"requeued":0,"recoveredPackages":0}
STARTUP_RECOVERY = {"state":"PENDING","stage":"","attempt":0,"lastError":"","updatedAt":_now()}
STATUS_CACHE = AuditStatusCache(STORE)
STATUS_CACHE.start()
DB_WRITER = SerializedAuditDbWriter(STORE)
DB_WRITER.start()
WORKER_CONTROL_LOCK = threading.RLock()
PROBES = []
WORKERS = []
STARTUP_RECOVERY_THREAD = None
REPAIR_ENGINE = None

def _spawn_workers(reason="service start"):
    global PROBES, WORKERS
    PROBES = []
    WORKERS = []
    for lane in range(1, AUDIT_WORKER_COUNT + 1):
        probe = BrowserProbe()
        worker = CanonicalAuditWorker(STORE, probe, DB_WRITER, worker_lane=lane)
        PROBES.append(probe)
        WORKERS.append(worker)
        worker.start()
        worker._trace("INFO", f"Canonical audit lane {lane}/{AUDIT_WORKER_COUNT} spawned: {reason}")
    return WORKERS


def _retire_workers(reason="operator control"):
    global WORKERS, PROBES
    old = list(WORKERS)
    if not old:
        return {"hadWorkers": False, "joined": True, "workers": 0}
    for worker in old:
        try:
            worker._trace("WARN", f"Canonical audit worker retired: {reason}")
        except Exception:
            pass
        worker.stop()
    deadline = time.time() + CONTROL_WORKER_JOIN_SECONDS
    while any(w.is_alive() for w in old) and time.time() < deadline:
        time.sleep(0.05)
    joined = all(not w.is_alive() for w in old)
    return {"hadWorkers": True, "joined": joined, "workers": len(old)}


def _worker_status_payload():
    rows = []
    for worker in WORKERS:
        rows.append({
            "lane": worker.worker_lane,
            "alive": worker.is_alive(),
            "current": dict(worker.current or {}),
            "lastError": worker.last_error,
            "diagnostics": worker.snapshot(),
        })
    active = [r for r in rows if r.get("current") and r["current"].get("ordinal")]
    primary = min(active, key=lambda r: int(r["current"].get("ordinal") or 10**9)) if active else (rows[0] if rows else {"alive": False, "current": {}, "lastError": "", "diagnostics": {}})
    return primary, rows

def _run_startup_recovery():
    global PLAYABLE_RECOVERY, ALTERNATE_RECOVERY, RECOVERY, STARTUP_RECOVERY
    retry_seconds = max(1.0, float(os.environ.get("SBB_MEDIA_AUDIT_STARTUP_RECOVERY_RETRY_SECONDS", "3")))
    max_wait_seconds = max(30.0, float(os.environ.get("SBB_MEDIA_AUDIT_STARTUP_RECOVERY_MAX_WAIT_SECONDS", "300")))
    stages = [
        ("PLAYABLE_EVIDENCE", "PLAYABLE_RECOVERY", STORE.recover_transient_playable_quarantines),
        ("HEALTHY_ALTERNATIVES", "ALTERNATE_RECOVERY", STORE.recover_healthy_audit_alternatives),
        ("QUEUE_EXCEPTIONS", "RECOVERY", STORE.recover_exception_failures),
    ]
    for stage, target, fn in stages:
        started = _now(); attempt = 0
        while True:
            attempt += 1
            STARTUP_RECOVERY = {
                "state":"RUNNING", "stage":stage, "attempt":attempt,
                "lastError":"", "updatedAt":_now(),
            }
            try:
                result = dict(fn() or {})
                result["state"] = "DONE"
                result["attempts"] = attempt
                if target == "PLAYABLE_RECOVERY":
                    PLAYABLE_RECOVERY = result
                elif target == "ALTERNATE_RECOVERY":
                    ALTERNATE_RECOVERY = result
                else:
                    RECOVERY = result
                break
            except Exception as exc:
                if _is_db_locked(exc):
                    STARTUP_RECOVERY = {
                        "state":"WAITING_DATABASE_LOCK", "stage":stage, "attempt":attempt,
                        "lastError":f"{type(exc).__name__}: {exc}", "updatedAt":_now(),
                    }
                    # Startup recovery is deliberately fail-soft.  Heartbeat, status,
                    # and workers remain alive while this maintenance pass waits.
                    if _now() - started >= max_wait_seconds:
                        STARTUP_RECOVERY["state"] = "WAITING_DATABASE_LOCK_LONG"
                    # Never give up on queue-restart recovery: old ACTIVE ordinals
                    # must eventually be returned to PENDING, but this retry runs
                    # entirely off the heartbeat/service-readiness path.
                    time.sleep(retry_seconds)
                    continue
                traceback.print_exc()
                failed = {
                    "state":"ERROR", "attempts":attempt,
                    "error":f"{type(exc).__name__}: {exc}",
                }
                if target == "PLAYABLE_RECOVERY":
                    PLAYABLE_RECOVERY = failed
                elif target == "ALTERNATE_RECOVERY":
                    ALTERNATE_RECOVERY = failed
                else:
                    RECOVERY = failed
                break
    STARTUP_RECOVERY = {"state":"DONE","stage":"COMPLETE","attempt":0,"lastError":"","updatedAt":_now()}
    try:
        STATUS_CACHE.request_refresh()
    except Exception:
        pass
    if RECOVERY.get("requeued") and WORKERS:
        WORKERS[0]._trace(
            "WARN",
            f"Recovered {RECOVERY['requeued']} prior worker/infrastructure failures for deterministic retry",
            runId=RECOVERY.get("runId"),
        )


def _start_startup_recovery():
    global STARTUP_RECOVERY_THREAD
    STARTUP_RECOVERY_THREAD = threading.Thread(
        target=_run_startup_recovery,
        name="media-audit-startup-recovery",
        daemon=True,
    )
    STARTUP_RECOVERY_THREAD.start()
    return STARTUP_RECOVERY_THREAD


_spawn_workers("service start")
_start_startup_recovery()
REPAIR_ENGINE = MediaRepairEngine(STORE, DB_WRITER)
REPAIR_ENGINE.start()


def _json(handler, payload, status=200):
    body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    handler.send_response(status)
    origin = str(handler.headers.get("Origin") or "")
    if origin and (origin.endswith(".github.io") or origin.startswith("http://localhost") or origin.startswith("http://127.0.0.1")):
        handler.send_header("Access-Control-Allow-Origin", origin)
    handler.send_header("Vary", "Origin")
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers(); handler.wfile.write(body)


def _body(handler, max_bytes=65536):
    length = min(max_bytes, int(handler.headers.get("Content-Length") or 0))
    return json.loads(handler.rfile.read(length).decode("utf-8") or "{}")


class Handler(BaseHTTPRequestHandler):
    server_version = "SportsBigBoardMediaAudit/" + APP_VERSION

    def log_request(self, code='-', size='-'):
        if str(code).startswith(('4', '5')):
            self.log_message("%s %s -> %s", self.command, self.path.partition('?')[0][:120], code)

    def log_message(self, fmt, *args):
        print("[media-audit-api] " + fmt % args, flush=True)

    def do_OPTIONS(self):
        self.send_response(204)
        origin = str(self.headers.get("Origin") or "")
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Max-Age", "600")
        self.end_headers()

    def do_GET(self):
        parsed = urlparse(self.path); qs = parse_qs(parsed.query)
        try:
            if parsed.path == "/status":
                # Deliberately memory-only: the operator heartbeat must remain cheap
                # even when inventory/catalog SQLite reads are slow or contended.
                cached = STATUS_CACHE.snapshot()
                primary_worker, worker_rows = _worker_status_payload()
                browser_names = [getattr(p, "browser", "") for p in PROBES if getattr(p, "browser", "")]
                browser_errors = [getattr(p, "last_error", "") for p in PROBES if getattr(p, "last_error", "")]
                primary_worker = {
                    **primary_worker,
                    "recoveredExceptionFailures": RECOVERY,
                    "recoveredPlayableEvidence": PLAYABLE_RECOVERY,
                    "recoveredAlternatives": ALTERNATE_RECOVERY,
                }
                return _json(self, {
                    "ok": True, "version": APP_VERSION, "generation": AUDIT_GENERATION,
                    "canonical": True, "browserOwned": False, "probeUrl": PROBE_URL,
                    "timezone": AUDIT_TIMEZONE, "browser": browser_names[0] if browser_names else "",
                    "browserError": browser_errors[0] if browser_errors else "",
                    "storageReadError": cached.get("storageReadError", ""),
                    "statusCacheAgeSeconds": cached.get("ageSeconds", 0),
                    "repairPacing": AUDIT_PACER.snapshot(),
                    "workerCount": AUDIT_WORKER_COUNT, "workers": worker_rows, "worker": primary_worker,
                    "dbWriter": DB_WRITER.snapshot(),
                    "startupRecovery": dict(STARTUP_RECOVERY),
                    "repair": {**(cached.get("repairSummary") or {}), "worker": REPAIR_ENGINE.snapshot() if REPAIR_ENGINE else {}},
                    "run": cached.get("run"), "summary": cached.get("summary") or {},
                    "newestEligibleDate": cached.get("newestEligibleDate", "")
                })
            if parsed.path == "/inventory":
                return _json(self, {"ok": True, **STORE.inventory(limit=(qs.get("limit") or [100])[-1], offset=(qs.get("offset") or [0])[-1], league=(qs.get("league") or [""])[-1], health=(qs.get("health") or [""])[-1], search=(qs.get("search") or [""])[-1])})
            if parsed.path == "/event":
                event_key = str((qs.get("event") or [""])[-1])
                return _json(self, {"ok": True, **STORE.event_detail(event_key)})
            if parsed.path == "/repairs":
                return _json(self, {"ok": True, **STORE.repair_queue(limit=(qs.get("limit") or [100])[-1], offset=(qs.get("offset") or [0])[-1], state=(qs.get("state") or [""])[-1])})
            if parsed.path == "/rehydration.json":
                return _json(self, STORE.rehydration_manifest())
            if parsed.path == "/failures.csv":
                manifest = STORE.rehydration_manifest(); out = io.StringIO(); writer = csv.writer(out)
                writer.writerow(["date", "league", "eventId", "game", "health", "rehydrationState", "reason"])
                for g in manifest["games"]: writer.writerow([g["date"], g["league"], g["eventId"], g["game"], g["health"], g["rehydrationState"], g["reason"]])
                raw = out.getvalue().encode("utf-8")
                self.send_response(200)
                origin=str(self.headers.get("Origin") or "")
                if origin and (origin.endswith(".github.io") or origin.startswith("http://localhost") or origin.startswith("http://127.0.0.1")):
                    self.send_header("Access-Control-Allow-Origin",origin)
                self.send_header("Vary","Origin"); self.send_header("Content-Type", "text/csv; charset=utf-8"); self.send_header("Content-Disposition", "attachment; filename=sports-big-board-media-audit-failures.csv"); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw); return
            return _json(self, {"ok": False, "error": "NOT_FOUND"}, 404)
        except Exception as exc:
            traceback.print_exc(); return _json(self, {"ok": False, "error": "MEDIA_AUDIT_API_ERROR", "message": f"{type(exc).__name__}: {exc}"}, 500)

    def do_POST(self):
        parsed = urlparse(self.path)
        try:
            body = _body(self)
            if parsed.path == "/start":
                # START replaces any previous worker/run atomically. A stale in-flight
                # discovery request from the old run can never coexist as authority.
                with WORKER_CONTROL_LOCK:
                    existing = STORE.active_run()
                    if existing and existing.get("state") in {"RUNNING", "PAUSED"}:
                        STORE.set_run_state("STOPPED")
                    retired = _retire_workers("new audit run requested")
                    run = STORE.start_run(body.get("mode") or "ALL", body.get("startDate") or "")
                    _spawn_workers("new audit run")
                    STATUS_CACHE.request_refresh()
                return _json(self, {"ok": True, "run": run, "workerReset": retired})
            if parsed.path == "/pause":
                run = STORE.set_run_state("PAUSED"); STATUS_CACHE.request_refresh(); return _json(self, {"ok": True, "run": run})
            if parsed.path == "/resume":
                run = STORE.set_run_state("RUNNING"); STATUS_CACHE.request_refresh(); return _json(self, {"ok": True, "run": run})
            if parsed.path == "/stop":
                with WORKER_CONTROL_LOCK:
                    run = STORE.set_run_state("STOPPED")
                    retired = _retire_workers("audit stopped")
                    STATUS_CACHE.request_refresh()
                    _spawn_workers("idle after stop")
                return _json(self, {"ok": True, "run": run, "workerReset": retired})
            if parsed.path == "/reset":
                with WORKER_CONTROL_LOCK:
                    existing = STORE.active_run()
                    if existing and existing.get("state") in {"RUNNING", "PAUSED"}:
                        STORE.set_run_state("STOPPED")
                    retired = _retire_workers("audit reset")
                    result = STORE.reset_run(recertify=bool(body.get("recertify")))
                    _spawn_workers("idle after reset")
                    STATUS_CACHE.request_refresh()
                return _json(self, {**result, "workerReset": retired, "run": None})
            return _json(self, {"ok": False, "error": "NOT_FOUND"}, 404)
        except Exception as exc:
            traceback.print_exc(); return _json(self, {"ok": False, "error": "MEDIA_AUDIT_API_ERROR", "message": f"{type(exc).__name__}: {exc}"}, 500)


def main():
    from sbb_http_handoff import listener
    server = listener(ThreadingHTTPServer, (HOST, PORT), Handler)
    print(f"Sports Big Board canonical Media Audit {AUDIT_GENERATION} listening on http://{HOST}:{PORT}", flush=True)
    print(f"Probe origin: {PROBE_URL}", flush=True)
    stop = threading.Event()
    def shutdown(_sig, _frame):
        stop.set(); _retire_workers("service shutdown");
        if REPAIR_ENGINE: REPAIR_ENGINE.stop()
        DB_WRITER.stop(); STATUS_CACHE.stop(); threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, shutdown); signal.signal(signal.SIGINT, shutdown)
    try: server.serve_forever(poll_interval=0.5)
    finally:
        _retire_workers("service close")
        if REPAIR_ENGINE: REPAIR_ENGINE.stop()
        DB_WRITER.stop(); STATUS_CACHE.stop(); server.server_close()


if __name__ == "__main__":
    main()
