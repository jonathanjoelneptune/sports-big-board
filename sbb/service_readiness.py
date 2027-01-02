"""Small, read-only public readiness report. Never publish systemd output or internal paths."""
import json
import os
from pathlib import Path
import stat
import time

# Stable diagnostic codes only. Never return free-form operator messages.
_PUBLIC_ALERTS = frozenset({
    "CPU_HIGH", "MEMORY_LOW", "RESOURCE_METRICS_MISSING", "GUARD_STATE_INVALID",
    "BACKUP_UNHEALTHY", "AUDIT_BROWSER_ERROR", "AUDIT_STORAGE_ERROR",
    "MAIN_UNAVAILABLE", "AUDIT_UNAVAILABLE", "RECOVERY_LIMITED",
    "GUARD_STATE_WRITE_FAILED", "SENTINEL_WRITE_FAILED", "REPORT_WRITE_FAILED",
    "RECOVERY_COMMAND_FAILED",
} | {disk+"_"+suffix for disk in ("CACHE","STATE","ROOT")
     for suffix in ("RESERVE_WITHIN_7D","STORAGE_PRESSURE","MOUNT_MISSING")})


def readiness(state, *, now=None, fallback=Path("/run/sbb-health-guard")):
    now = time.time() if now is None else now
    newest, stamp = {}, 0
    for folder in (Path(state), fallback):
        try:
            fd = os.open(folder / "health-guard.json", os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
            with os.fdopen(fd, "rb") as f:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    continue
                report = json.loads(f.read(65536))
            ts = int(report["checkedAt"])
            if stamp < ts <= now + 5:
                newest, stamp = report, ts
        except (KeyError, ValueError, TypeError, OSError, OverflowError):
            continue
    if not stamp and os.getenv("SBB_HEALTH_GUARD_REQUIRED") != "1":
        return {"ok": True, "monitor": "unconfigured"}, 200
    if not stamp or now - stamp > 180 or newest.get("status") not in ("healthy", "degraded", "critical"):
        return {"ok": False, "monitor": "stale"}, 503
    services = newest.get("services") or {}
    backup = newest.get("backup") or {}
    if not isinstance(services, dict) or not isinstance(backup, dict):
        return {"ok": False, "monitor": "invalid"}, 503
    def good(name):
        row = services.get(name)
        return isinstance(row, dict) and row.get("ok") is True
    ready = good("main") and newest.get("status") != "critical"
    alerts = newest.get("alerts")
    codes = sorted({s for s in alerts if isinstance(s, str) and s in _PUBLIC_ALERTS}) if isinstance(alerts,list) else []
    return {"ok": ready, "monitor": newest["status"], "checkedAt": stamp,
            "reasons": codes, "resourcePressure": newest.get("resourcePressure") is True,
            "auditReady": good("audit"), "backupHealthy": backup.get("ok") is True,
            "offsiteVerified": backup.get("ok") is True and (backup.get("offsiteVerified") is True or backup.get("status") == "verified"),
            "storagePressure": bool(newest.get("storagePressure"))}, 200 if ready else 503
