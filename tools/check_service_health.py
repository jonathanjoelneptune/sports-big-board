#!/usr/bin/env python3
"""Read-only public uptime check. Emit fixed alerts, never URLs or response bodies."""
import http.client
import json
import os
from pathlib import Path
import signal
import time
from datetime import datetime
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
TICKER = "https://raw.githubusercontent.com/jonathanjoelneptune/sports-big-board/main/data/sports-ticker.json"
LIMIT = 2 * 1024 * 1024


def fetch(url):
    # No proxy, credentials, redirects or body logging. Only HTTPS endpoints.
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username is not None or parts.query or parts.fragment:
        raise ValueError("invalid endpoint")
    conn = http.client.HTTPSConnection(parts.hostname, parts.port, timeout=7)
    try:
        conn.request("GET", parts.path, headers={"Cache-Control": "no-cache", "User-Agent": "SBB-health/1"})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("non-200")
        body = response.read(LIMIT + 1)
        if len(body) > LIMIT:
            raise ValueError("oversized")
        data = json.loads(body)
        if not isinstance(data, dict):
            raise ValueError("object required")
        return data
    finally:
        conn.close()


def check(base, expected, now, read=fetch):
    alerts = []
    age = None
    base = base.strip().rstrip("/")

    def probe(name, url):
        try:
            return read(url)
        except (OSError, http.client.HTTPException, ValueError, OverflowError, RecursionError):
            alerts.append(name + "_UNAVAILABLE")
            return None

    if not base:
        alerts.append("API_BASE_MISSING")
    else:
        status = probe("STATUS", base + "/api/status")
        if status is not None:
            if status.get("ok") is not True:
                alerts.append("STATUS_UNHEALTHY")
            if not expected or status.get("version") != expected:
                alerts.append("VERSION_MISMATCH")
        ready = probe("READINESS", base + "/api/health/ready")
        if ready is not None:
            if ready.get("ok") is not True or ready.get("monitor") != "healthy":
                alerts.append("GUARD_UNHEALTHY")
            stamp = ready.get("checkedAt")
            if type(stamp) is not int or not -5 <= now - stamp <= 180:
                alerts.append("GUARD_STALE")
            if ready.get("storagePressure") is True:
                alerts.append("STORAGE_PRESSURE")
            if ready.get("auditReady") is not True:
                alerts.append("AUDIT_NOT_READY")
            if ready.get("backupHealthy") is not True or ready.get("offsiteVerified") is not True:
                alerts.append("BACKUP_UNVERIFIED")
        audit = probe("AUDIT", base + "/api/media-audit/status")
        if audit is not None and (audit.get("ok") is not True or audit.get("storageReadError") or audit.get("browserError")):
            alerts.append("AUDIT_UNHEALTHY")

    # Independent publishers share a freshness objective. Report the age of
    # the newest verified source check, even when one publisher is unavailable.
    ticker_error = "TICKER_UNAVAILABLE"
    publisher = None
    endpoints = [("github", TICKER)]
    if base:
        endpoints.append(("vm", base + "/api/ticker/edition"))
    for name, url in endpoints:
        try:
            ticker = read(url)
            if not isinstance(ticker, dict) or (name == "vm" and
                    (ticker.get("ok") is not True or not ticker.get("headlineCount"))):
                continue
        except (OSError, http.client.HTTPException, ValueError, OverflowError, RecursionError, LookupError):
            continue
        try:
            stamp = datetime.fromisoformat(str(ticker.get("checkedAt") or ticker.get("generatedAt", "")).replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                raise ValueError("timezone required")
            candidate = now - int(stamp.timestamp())
            if candidate < -60:
                ticker_error = "TICKER_CLOCK_INVALID"
            elif age is None or candidate < age:
                age, publisher = candidate, name
        except (ValueError, OSError, OverflowError):
            ticker_error = "TICKER_TIME_INVALID"
    if age is None:
        alerts.append(ticker_error)
    elif age > 3600:
        alerts.append("TICKER_STALE")
    return {"ok": not alerts, "alerts": alerts, "tickerAgeSeconds": age, "tickerPublisher": publisher}


def main():
    def deadline(*_):
        print('{"ok":false,"alerts":["MONITOR_TIMEOUT"]}', flush=True)
        raise SystemExit(1)

    if hasattr(signal, "SIGALRM"):
        signal.signal(signal.SIGALRM, deadline)
        signal.alarm(40)
    try:
        expected = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        result = check(os.getenv("SBB_API_BASE_URL", ""), expected, int(time.time()))
    except Exception:
        result = {"ok": False, "alerts": ["MONITOR_ERROR"]}
    finally:
        if hasattr(signal, "SIGALRM"):
            signal.alarm(0)
    print(json.dumps(result, separators=(",", ":")))
    return int(not result["ok"])


if __name__ == "__main__":
    raise SystemExit(main())
