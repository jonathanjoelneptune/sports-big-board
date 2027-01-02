#!/usr/bin/env python3
"""One bounded, local Sports Big Board health check. Invoked by a systemd timer."""
import json
import os
import re
import stat
import subprocess
import tempfile
import time
from http.client import HTTPConnection, HTTPException
from pathlib import Path

STATE = Path("/var/lib/sports-big-board")
CACHE = Path("/var/lib/sbb-media-cache")
CACHE_ENV = Path("/etc/sports-big-board/cache.env")
CACHE_SCAN_LIMIT = 8192
# Mirror the managed groups in sbb/media_storage.py. This root-owned guard
# runs in isolation and must never import code from the writable release tree.
MEDIA_FILE = re.compile(r"[a-f0-9]{64}\.(?:json|head|tail|mp4|part)(?:\.(?:tmp|streamtmp|hybridtmp))?")
MEDIA_CHUNKS = re.compile(r"[a-f0-9]{64}\.chunks")
MEDIA_PIECE = re.compile(r"\d+\.part(?:\.tmp)?")
DEPLOYING = Path("/run/sbb-deploying")
# Keep restart budgets out of the service user's writable state directory.
HISTORY = Path("/var/lib/sbb-health-guard/history.json")
FALLBACK = Path("/run/sbb-health-guard/health-guard.json")
UNITS = {"main": "sports-big-board.service", "audit": "sports-big-board-media-audit.service"}
GIB = 1024**3
COOLDOWN = 15 * 60
MAX_PER_HOUR = 2
MAX_BACKUP_AGE = 36 * 3600
WEEK = 7 * 86400


def read_json(path):
    # The reporter runs as root. Never follow a service-created symlink or FIFO.
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
            raise ValueError("unexpected file")
        obj = json.loads(f.read(65537))
        if not isinstance(obj, dict):
            raise ValueError("expected object")
        return obj


def write_json(path, obj, mode=0o644):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".guard-")
    try:
        with os.fdopen(fd, "w") as f:
            os.fchmod(f.fileno(), mode)
            json.dump(obj, f, separators=(",", ":"), allow_nan=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def disk(path, previous, latched=False):
    result = {"mounted": False, "pressure": True, "totalBytes": 0, "freeBytes": 0,
              "reserveBytes": GIB, "growthBytes": None, "readOnly": False}
    try:
        if path.is_symlink() or not path.is_mount():
            return result
        fs = os.statvfs(path)
        total, free = fs.f_blocks * fs.f_frsize, fs.f_bavail * fs.f_frsize
        reserve = max(GIB, (total + 4) // 5)
        clear_at = reserve + max(GIB // 4, total // 20)
        low = free < clear_at if latched or previous.get("pressure") else free <= reserve
        readonly = bool(fs.f_flag & os.ST_RDONLY)
        growth = None
        if previous.get("mounted") and previous.get("totalBytes") == total:
            growth = previous["freeBytes"] - free
        result.update(mounted=True, pressure=(low or readonly or (fs.f_files > 0 and fs.f_favail < 128)),
                      totalBytes=total, freeBytes=free, reserveBytes=reserve, readOnly=readonly,
                      growthBytes=growth, freeInodes=fs.f_favail)
    except OSError:
        pass
    return result


def cache_limit():
    """Accept only the deployed mount and explicit positive media budget."""
    try:
        with os.fdopen(os.open(CACHE_ENV, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
            info = os.fstat(f.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o022 or info.st_size > 4096):
                return None
            lines = f.read(4097).decode("ascii").splitlines()
        env = dict(line.split("=", 1) for line in lines)
        if (len(env) == len(lines) == 4 and env["SBB_MEDIA_CACHE_DIR"] == str(CACHE)
                and env["SBB_MEDIA_CACHE_REQUIRE_MOUNT"] == "1"
                and re.fullmatch("[1-9][0-9]*", env["SBB_MEDIA_CACHE_TTL"])
                and re.fullmatch("[1-9][0-9]*", env["SBB_MEDIA_CACHE_MAX_BYTES"])):
            return int(env["SBB_MEDIA_CACHE_MAX_BYTES"])
    except (KeyError, OSError, ValueError):
        pass
    return None


def managed_media():
    """Read only file stats, at most one level of managed chunks, once per hour."""
    deadline = time.monotonic() + 1
    count = logical = allocated = 0

    def scan(path, parent=None, device=None):
        nonlocal count, logical, allocated
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        try:
            root = os.fstat(fd)
            if device is not None and root.st_dev != device:
                raise ValueError
            files = MEDIA_FILE if parent is None else MEDIA_PIECE
            with os.scandir(fd) as entries:
                for entry in entries:
                    count += 1
                    if count > CACHE_SCAN_LIMIT or time.monotonic() > deadline:
                        raise ValueError
                    if parent is None and MEDIA_CHUNKS.fullmatch(entry.name):
                        scan(entry.name, fd, root.st_dev)
                    elif files.fullmatch(entry.name):
                        info = entry.stat(follow_symlinks=False)
                        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_dev != root.st_dev:
                            raise ValueError
                        logical += info.st_size
                        allocated += info.st_blocks * 512
        finally:
            os.close(fd)

    try:
        scan(CACHE)
        return logical, allocated
    except (OSError, ValueError):
        return None


def cache_samples(history, row, samples, new):
    # Preserve the original [time, free] pairs for rollback. Retain a separate
    # series only while we have comparable observations on the same volume.
    limit = cache_limit()
    if limit is None or row["pressure"]:
        return []
    saved = history.get("hourly", {}).get("managedMedia", [])
    prior = samples[:-1] if new else samples
    media = []
    if prior and saved and saved[-1][:2] == prior[-1] and saved[-1][4] == limit:
        media = [s for s in saved if s[0] >= samples[0][0]]
    if new:
        usage = managed_media()
        if not usage or usage[0] > limit or usage[1] > row["totalBytes"] - row["freeBytes"]:
            return []
        media.append([*samples[-1], *usage, limit])
    return media[-169:]


def cache_forecast(samples, row, linear):
    """Assume the cache fills immediately, then extrapolate growth outside it."""
    if len(samples) < 2:
        return linear
    first, last = samples[0], samples[-1]
    elapsed = last[0] - first[0]
    if elapsed < 7200:
        return linear
    limit = last[4]
    remaining = limit - min(last[2], last[3])
    headroom = min(row["freeBytes"], last[1]) - row["reserveBytes"] - remaining
    if headroom <= 0:
        return linear
    # Never credit more growth than both file lengths and disk blocks prove.
    managed = min(last[2] - first[2], last[3] - first[3])
    other = first[1] - last[1] - managed
    row.update(managedBytes=last[2], managedLimitBytes=limit,
               unmanagedGrowthBytesPerDay=round(other * 86400 / elapsed))
    return headroom * elapsed / other if other > 0 else None


def forecast(now, history, disks, alerts):
    """Predict reserve exhaustion at the observed net hourly growth rate."""
    out = {}
    for key, row in disks.items():
        if not row["mounted"]:
            continue
        previous = history.get("disks", {}).get(key, {})
        samples = history.get("hourly", {}).get(key, [])
        if previous.get("totalBytes") != row["totalBytes"] or not previous.get("mounted"):
            samples = []
        samples = [[t, b] for t, b in samples if 0 <= now - t <= WEEK]
        new = not samples or now - samples[-1][0] >= 3600
        if new:
            samples.append([now, row["freeBytes"]])
        out[key] = samples[-169:]
        if key == "cache":
            out["managedMedia"] = cache_samples(history, row, samples, new)
        elapsed = samples[-1][0] - samples[0][0]
        row.update(growthBytesPerDay=None, hoursToReserve=None)
        if elapsed >= 7200:
            growth = samples[0][1] - samples[-1][1]
            row["growthBytesPerDay"] = round(growth * 86400 / elapsed)
            headroom = max(0, samples[-1][1] - row["reserveBytes"])
            seconds = headroom * elapsed / growth if growth > 0 else None
            if key == "cache":
                seconds = cache_forecast(out["managedMedia"], row, seconds)
            if seconds is not None:
                row["hoursToReserve"] = round(seconds / 3600, 1)
                if seconds <= WEEK and not row["pressure"]:
                    alerts.append(key.upper() + "_RESERVE_WITHIN_7D")
    return out


def resources(previous):
    row = {"memoryAvailableBytes": None, "memoryTotalBytes": None, "cpuPercent": None}
    cpu = []
    try:
        mem = {k: int(v.split()[0]) * 1024 for k, v in
               (line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
               if k in ("MemTotal", "MemAvailable")}
        row.update(memoryAvailableBytes=mem["MemAvailable"], memoryTotalBytes=mem["MemTotal"])
        with open("/proc/stat") as f:
            values = list(map(int, f.readline().split()[1:9]))
        cpu = [sum(values), sum(values[3:5])]
        if previous and cpu[0] > previous[0] and cpu[1] >= previous[1]:
            idle = (cpu[1] - previous[1]) / (cpu[0] - previous[0])
            row["cpuPercent"] = round(100 * max(0.0, 1.0 - idle), 1)
    except (OSError, ValueError, KeyError):
        pass
    return row, cpu


def resource_pressure(now, previous, metrics, alerts):
    """Reject spikes. Resume only after crossing a lower load threshold."""
    continuous = 0 < now - previous.get("checkedAt", 0) <= 150
    memory, total = metrics["memoryAvailableBytes"], metrics["memoryTotalBytes"]
    if memory is None or not total:
        alerts.append("RESOURCE_METRICS_MISSING")
    free_pct = None if memory is None or not total else memory * 100 / total
    result = {}
    for key, value, onset, clear, code in (
        ("cpu", metrics["cpuPercent"], 95, 85, "CPU_HIGH"),
        ("memory", None if free_pct is None else 100 - free_pct, 90, 85, "MEMORY_LOW")
    ):
        old = previous.get("resourceState", {}).get(key, {})
        since = old.get("since") if continuous else None
        active = old.get("active", False)
        if value is not None and value < clear:
            since, active = None, False
        elif not active:
            if value is None or value < onset:
                since = None
            elif since is None:
                since = now
            active = since is not None and now - since > 300
        result[key] = {"since": since, "active": active}
        if active:
            alerts.append(code)
    return result


def backup_health(now):
    result = {"ok": False, "status": "unknown", "ageSec": None, "remoteAgeSec": None}
    try:
        data = read_json(STATE / "backup-health.json")
        if data.get("status") in ("verified", "local_only", "failed", "running"):
            result["status"] = data["status"]
        for key, field in (("lastSuccessAt", "ageSec"), ("lastRemoteSuccessAt", "remoteAgeSec")):
            stamp = int(data.get(key) or 0)
            if 0 < stamp <= now:
                result[field] = now - stamp
        age, remote = result["ageSec"], result["remoteAgeSec"]
        running = result["status"] == "running" and 0 <= now - int(data["checkedAt"]) <= 90 * 60
        result["ok"] = (age is not None and age <= MAX_BACKUP_AGE and
                        ((data.get("ok") is True and result["status"] in ("verified", "local_only")) or running)
                        and (not data.get("remoteConfigured") or
                             (remote is not None and remote <= MAX_BACKUP_AGE and
                              (data.get("remoteVerified") is True or running))))
        # During a long backup the previous, still-fresh remote set remains
        # restorable. Never grant this grace period after a failed run.
        result["offsiteVerified"] = bool(result["ok"] and data.get("remoteConfigured") and
                                         (running or result["status"] == "verified"))
    except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
        pass
    return result


def systemctl(*args):
    try:
        p = subprocess.run(["/usr/bin/systemctl", *args], capture_output=True, text=True, timeout=4)
        if p.returncode == 0:
            return p.stdout
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def service(name):
    fields = "ActiveState,MainPID,NRestarts,UnitFileState,ExecMainStartTimestampMonotonic"
    raw = systemctl("show", "--property=" + fields, UNITS[name]) or ""
    meta = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
    state = meta.get("ActiveState")
    if state not in ("active", "failed", "inactive", "activating", "deactivating", "reloading"):
        state = "unknown"
    result = {"ok": False, "activeState": state, "enabled": meta.get("UnitFileState") == "enabled",
              "running": meta.get("MainPID", "0").isdigit() and int(meta.get("MainPID", "0")) > 0,
              "restarts": int(meta["NRestarts"]) if meta.get("NRestarts", "").isdigit() else None,
              "latencyMs": None}
    # The production catalog can take three minutes before binding port 8080.
    # Do not spend recovery attempts on a new process during its startup audit.
    started = meta.get("ExecMainStartTimestampMonotonic", "")
    if result["running"] and state == "active" and started.isdigit() and int(started):
        result["starting"] = 0 <= time.monotonic() - int(started) / 1_000_000 < 480
    port, path = (8080, "/api/status") if name == "main" else (8091, "/status")
    start = time.monotonic()
    conn = HTTPConnection("127.0.0.1", port, timeout=6 if name == "main" else 11)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        if response.status == 200:
            body = json.loads(response.read(512 * 1024))
            if isinstance(body, dict):
                result["ok"] = state == "active" and result["running"] and body.get("ok") is True
                if name == "audit":
                    result["storageError"] = bool(body.get("storageReadError"))
                    result["browserError"] = bool(body.get("browserError"))
    except (OSError, HTTPException, ValueError, RecursionError):
        pass
    finally:
        conn.close()
        result["latencyMs"] = round((time.monotonic() - start) * 1000)
    return result


def plan(now, prev, services, pressure, overloaded=False):
    # Never start a manually stopped unit. An audit that we paused is the sole exception.
    consecutive = 0 < now - prev.get("checkedAt", 0) <= 150
    def streak(key, condition):
        return (prev.get(key, 0) if consecutive else 0) + 1 if condition else 0
    busy = pressure or overloaded
    history = {"checkedAt": now, "pausedAudit": prev.get("pausedAudit", False),
               "pressure": streak("pressure", pressure), "clear": streak("clear", not busy)}
    for name, s in services.items():
        history[name] = streak(name, not s["ok"] and not s.get("starting") and not busy and s["activeState"] in ("active", "failed"))
    for key in ("mainTries", "auditTries", "stopTries"):
        history[key] = [t for t in prev.get(key, []) if now - t < 3600]

    audit = services["audit"]
    action = None
    if busy:
        if (overloaded or history["pressure"] >= 2) and audit["enabled"] and audit["activeState"] in ("active", "activating"):
            action = ("audit", "stop")
    elif history["clear"] >= 3:
        if audit["ok"]:
            history["pausedAudit"] = False
        for name in ("main", "audit"):
            s = services[name]
            if name == "audit" and not services["main"]["ok"]:
                continue
            if not s["enabled"]:
                continue
            if name == "audit" and history["pausedAudit"] and s["activeState"] == "inactive":
                action = (name, "start")
            elif history[name] >= 3:
                action = (name, "start" if s["activeState"] == "failed" else "try-restart")
            if action:
                break
    if action:
        name, verb = action
        tries = history[("stop" if verb == "stop" else name) + "Tries"]
        if len(tries) >= MAX_PER_HOUR or (tries and now - tries[-1] < COOLDOWN):
            return history, None, True
        tries.append(now)  # Write budget to private disk BEFORE issuing the command.
    return history, action, False


def check():
    if DEPLOYING.exists():
        return None
    now = int(time.time())
    alerts, actions = [], []
    try:
        prev = read_json(HISTORY)
    except FileNotFoundError:
        prev = {}
    except (OSError, ValueError, RecursionError):
        prev = {}
        alerts.append("GUARD_STATE_INVALID")

    sentinel = STATE / ".sbb-storage-pressure"
    prior = prev.get("disks", {})
    try:
        latched = not STATE.is_symlink() and STATE.is_mount() and stat.S_ISREG(sentinel.lstat().st_mode)
    except OSError:
        latched = False
    disks = {"state": disk(STATE, prior.get("state", {}), latched),
             "root": disk(Path("/"), prior.get("root", {}))}
    if CACHE.exists():
        disks["cache"] = disk(CACHE, prior.get("cache", {}))
    for name, info in disks.items():
        if not info["mounted"]:
            alerts.append(name.upper() + "_MOUNT_MISSING")
        elif info["pressure"]:
            alerts.append(name.upper() + "_STORAGE_PRESSURE")
    # An optional cache volume cannot stop catalog operations.
    pressure = disks["state"]["pressure"] or disks["root"]["pressure"]
    writable = disks["state"]["mounted"] and not disks["state"]["readOnly"]
    services = {key: service(key) for key in UNITS}
    for name, status in services.items():
        if not status["ok"]:
            alerts.append(name.upper() + "_UNAVAILABLE")
    if services["audit"].get("storageError"):
        alerts.append("AUDIT_STORAGE_ERROR")
    if services["audit"].get("browserError"):
        alerts.append("AUDIT_BROWSER_ERROR")
    backup = backup_health(now) if disks["state"]["mounted"] else {"ok": False, "status": "unknown", "ageSec": None, "remoteAgeSec": None}
    if not backup["ok"]:
        alerts.append("BACKUP_UNHEALTHY")
    metrics, cpu = resources(prev.get("cpu"))
    resource_state = resource_pressure(now, prev, metrics, alerts)
    overloaded = any(r["active"] for r in resource_state.values())
    history, action, limited = plan(now, prev, services, pressure, overloaded)
    history.update(disks=disks, cpu=cpu, hourly=forecast(now, prev, disks, alerts), resourceState=resource_state)
    if DEPLOYING.exists():
        return None
    if writable:
        try:
            if pressure:
                if not latched:
                    write_json(sentinel, {"since": now})
            else:
                sentinel.unlink(missing_ok=True)
        except OSError:
            alerts.append("SENTINEL_WRITE_FAILED")
            action = None if not pressure else action
    if limited:
        alerts.append("RECOVERY_LIMITED")
    try:
        write_json(HISTORY, history, 0o600)
    except OSError:
        alerts.append("GUARD_STATE_WRITE_FAILED")
        action = None
    if action and not DEPLOYING.exists():
        name, verb = action
        ok = systemctl("--no-block", verb, UNITS[name]) is not None
        actions.append({"service": name, "action": verb, "accepted": ok})
        if ok and verb == "stop":
            history["pausedAudit"] = True
            try:
                write_json(HISTORY, history, 0o600)
            except OSError:
                alerts.append("GUARD_STATE_WRITE_FAILED")
        if not ok:
            alerts.append("RECOVERY_COMMAND_FAILED")

    critical = pressure or not services["main"]["ok"] or "SENTINEL_WRITE_FAILED" in alerts
    report = {"checkedAt": now, "ok": not alerts, "status": "critical" if critical else "degraded" if alerts else "healthy",
              "storagePressure": pressure, "resourcePressure": overloaded,
              "disks": disks, "services": services, "backup": backup,
              "resources": metrics, "alerts": alerts, "actions": actions, "auditPausedByGuard": history["pausedAudit"]}
    try:
        if writable:
            write_json(STATE / "health-guard.json", report)
    except OSError:
        alerts.append("REPORT_WRITE_FAILED")
        report.update(ok=False, status="critical")
        writable = False
    if not writable:
        write_json(FALLBACK, report)
    return report


if __name__ == "__main__":
    result = check()
    if result:
        print(json.dumps({key: result[key] for key in ("checkedAt", "status", "alerts", "actions", "resources")} |
                         {"freeMiB": {k: v["freeBytes"] // 1048576 for k, v in result["disks"].items()},
                          "latencyMs": {k: v["latencyMs"] for k, v in result["services"].items()}},
                         separators=(",", ":")))
