"""Offline simulations. No real units, public HTTP calls or production paths."""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("health_guard", ROOT / "cloud/vm/health_guard.py")
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


class GuardTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "state"
        self.state.mkdir()
        self.cache = self.root / "cache"
        self.now = 1800000000
        self.gib = guard.GIB
        self.free = 7 * self.gib
        self.mounted = True
        self.services = {k: dict(ok=True, enabled=True, running=True, activeState="active", latencyMs=1)
                         for k in guard.UNITS}
        self.calls = []
        self.backup = dict(ok=True, status="verified", remoteConfigured=True, remoteVerified=True,
                           lastSuccessAt=self.now, lastRemoteSuccessAt=self.now, checkedAt=self.now,
                           error="untrusted detail must not be returned")
        self.backup_path = self.state / "backup-health.json"
        self.backup_path.write_text(json.dumps(self.backup))
        self.flag = self.state / ".sbb-storage-pressure"
        self.report = self.state / "health-guard.json"
        def mockfs(path):
            return SimpleNamespace(f_blocks=30 * self.gib, f_frsize=1, f_flag=0, f_files=9999, f_favail=8000,
                                   f_bavail=self.free if path == self.state else 10 * self.gib)
        def mockctl(*args):
            self.calls.append(args)
            return ""
        for p in (patch.multiple(guard, STATE=self.state, CACHE=self.cache, DEPLOYING=self.root / "deploy",
                                 HISTORY=self.root / "history.json", FALLBACK=self.root / "fallback.json",
                                 resources=lambda _: ({"cpuPercent": 30, "memoryTotalBytes": 100, "memoryAvailableBytes": 50}, [1, 1]),
                                 service=lambda name: self.services[name].copy(), systemctl=mockctl),
                  patch.object(guard.time, "time", lambda: self.now),
                  patch.object(guard.os, "statvfs", mockfs),
                  patch.object(Path, "is_mount", lambda p: p == Path("/") or (p == self.state and self.mounted))):
            p.start()
            self.addCleanup(p.stop)

    def tick(self, count=1):
        for _ in range(count):
            result = guard.check()
            self.now += 60
        return result

    def test_hysteresis_pause_and_resume(self):
        db = self.state / "history.sqlite3"
        db.write_bytes(b"untouched")
        self.assertEqual(self.tick()["status"], "healthy")
        self.free = 5 * self.gib
        first = self.tick()
        self.assertTrue(self.flag.is_file())
        self.assertFalse(self.calls)
        self.assertEqual(first["disks"]["state"]["growthBytes"], 2 * self.gib)
        self.assertTrue(self.tick()["auditPausedByGuard"])
        self.assertEqual(self.calls, [("--no-block", "stop", guard.UNITS["audit"])])
        self.services["audit"].update(activeState="inactive", ok=False)
        self.free = 7 * self.gib
        self.assertTrue(self.tick()["storagePressure"])
        self.free = 8 * self.gib
        self.assertFalse(self.tick(2)["storagePressure"])
        self.assertFalse(self.flag.exists())
        self.assertEqual(len(self.calls), 1)
        self.tick()
        self.assertEqual(self.calls[-1], ("--no-block", "start", guard.UNITS["audit"]))
        self.services["audit"].update(activeState="active", ok=True)
        self.assertFalse(self.tick()["auditPausedByGuard"])
        self.assertEqual(db.read_bytes(), b"untouched")

    def test_missing_state_never_writes_under_unmounted_directory(self):
        self.mounted = False
        result = self.tick()
        self.assertIn("STATE_MOUNT_MISSING", result["alerts"])
        self.assertEqual(result, json.loads(guard.FALLBACK.read_text()))
        self.assertFalse(self.report.exists() or self.flag.exists())

    def test_optional_cache_cannot_pause_catalog(self):
        self.cache.mkdir()
        result = self.tick(3)
        self.assertIn("CACHE_MOUNT_MISSING", result["alerts"])
        self.assertFalse(self.flag.exists() or self.calls or result["storagePressure"])

    def test_no_intervention_while_deploying(self):
        self.free = 0
        guard.DEPLOYING.touch()
        self.assertIsNone(self.tick(4))
        self.assertFalse(self.calls or self.flag.exists() or self.report.exists() or guard.HISTORY.exists())

    def test_failure_budget_and_manual_stop(self):
        self.services["main"].update(ok=False)
        self.tick(2)
        self.assertFalse(self.calls)
        self.tick()
        self.assertEqual(self.calls, [("--no-block", "try-restart", guard.UNITS["main"])])
        self.assertIn("RECOVERY_LIMITED", self.tick(14)["alerts"])
        self.assertEqual(len(self.calls), 1)
        self.tick(28)
        self.assertEqual(len(self.calls), 2)
        self.services["main"].update(activeState="inactive")
        self.tick(4)
        self.assertEqual(len(self.calls), 2)

    def test_no_auto_revival_of_disabled_or_manually_inactive_audit(self):
        self.services["audit"].update(ok=False, activeState="inactive")
        self.free = 0
        self.tick(3)
        self.free = 10 * self.gib
        self.tick(4)
        self.services["audit"].update(activeState="failed", enabled=False)
        self.tick(4)
        self.assertFalse(self.calls)

    def test_cold_start_does_not_trigger_recovery(self):
        self.services["main"].update(ok=False, starting=True)
        self.tick(7)
        self.assertFalse(self.calls)
        self.services["main"]["starting"] = False
        self.tick(3)
        self.assertEqual(self.calls, [("--no-block", "try-restart", guard.UNITS["main"])])

    def test_command_failure_and_unpersisted_budget(self):
        self.services["main"].update(ok=False, activeState="failed")
        with patch.object(guard, "systemctl", return_value=None):
            self.assertIn("RECOVERY_COMMAND_FAILED", self.tick(3)["alerts"])
        self.tick()
        self.assertFalse(self.calls)
        self.services["main"].update(ok=True, activeState="active")
        self.services["audit"].update(ok=False)
        with patch.object(guard, "HISTORY", self.root / "missing" / "history"):
            self.assertIn("GUARD_STATE_WRITE_FAILED", self.tick(4)["alerts"])
        self.assertFalse(self.calls)

    def test_backup_age_redaction_and_invalid_file(self):
        self.backup.update(lastRemoteSuccessAt=self.now - 40 * 3600)
        self.backup_path.write_text(json.dumps(self.backup))
        self.assertIn("BACKUP_UNHEALTHY", self.tick()["alerts"])
        self.assertNotIn("untrusted", self.report.read_text())
        self.backup_path.write_text("not-json")
        self.assertFalse(self.tick()["backup"]["ok"])
        self.backup_path.unlink()
        self.backup_path.symlink_to(self.report)
        self.assertEqual(self.tick()["backup"]["status"], "unknown")

    def test_small_disk_reserve(self):
        fs = SimpleNamespace(f_blocks=3 * self.gib, f_frsize=1, f_flag=0, f_files=9999, f_favail=8000,
                             f_bavail=self.gib - 1)
        with patch.object(guard.os, "statvfs", return_value=fs):
            check = guard.disk(self.state, {})
        self.assertEqual(check["reserveBytes"], self.gib)
        self.assertTrue(check["pressure"])

    def test_hourly_growth_is_bounded_and_warns_before_pressure(self):
        self.free = 12 * self.gib
        self.tick()
        for _ in range(2):
            self.now += 3540
            self.free -= self.gib // 2
            result = self.tick()
        self.assertIn("STATE_RESERVE_WITHIN_7D", result["alerts"])
        self.assertEqual(result["disks"]["state"]["hoursToReserve"], 10)
        self.assertFalse(self.flag.exists() or self.calls)
        history = json.loads(guard.HISTORY.read_text())
        for _ in range(180):
            self.now += 3600
            history["hourly"] = guard.forecast(self.now, history, result["disks"], [])
        self.assertEqual(len(history["hourly"]["state"]), 169)
        self.now += 8 * 86400
        self.assertNotIn("STATE_RESERVE_WITHIN_7D", self.tick()["alerts"])

    def test_spikes_do_not_stop_audit_and_pressure_has_hysteresis(self):
        metrics = dict(memoryAvailableBytes=50, memoryTotalBytes=100, cpuPercent=99)
        with patch.object(guard, "resources", return_value=(metrics, [50, 20])):
            self.assertFalse(self.tick(6)["resourcePressure"])
            self.assertFalse(self.calls)
            metrics["cpuPercent"] = 40
            self.tick()
            metrics["memoryAvailableBytes"] = 5
            self.assertIn("MEMORY_LOW", self.tick(7)["alerts"])
            self.assertEqual(self.calls, [("--no-block", "stop", guard.UNITS["audit"])])
            self.assertFalse(self.flag.exists())
            self.services["audit"].update(activeState="inactive", ok=False)
            metrics["memoryAvailableBytes"] = 14
            self.assertTrue(self.tick(3)["resourcePressure"])
            metrics["memoryAvailableBytes"] = 25
            self.assertFalse(self.tick(3)["resourcePressure"])
            self.assertEqual(self.calls[-1], ("--no-block", "start", guard.UNITS["audit"]))
            self.assertEqual(len(self.calls), 2)

    def test_sustained_cpu_pressure_can_only_pause_optional_audit(self):
        metrics = dict(memoryAvailableBytes=50, memoryTotalBytes=100, cpuPercent=96)
        with patch.object(guard, "resources", return_value=(metrics, [50, 20])):
            result = self.tick(7)
        self.assertIn("CPU_HIGH", result["alerts"])
        self.assertEqual(result["status"], "degraded")
        self.assertEqual(self.calls, [("--no-block", "stop", guard.UNITS["audit"])])

    def test_symlinks_cannot_redirect_root_writes(self):
        target = self.root / "unrelated"
        target.write_bytes(b"untouched")
        self.flag.symlink_to(target)
        self.report.symlink_to(target)
        self.free = self.gib
        self.tick()
        self.assertFalse(self.flag.is_symlink() or self.report.is_symlink())
        self.assertEqual(target.read_bytes(), b"untouched")


class LocalProbeTest(unittest.TestCase):
    def test_http_and_process_must_agree(self):
        metadata = "ActiveState=active\nMainPID=100\nUnitFileState=enabled\nNRestarts=3"
        with patch.object(guard, "systemctl", return_value=metadata), patch.object(guard, "HTTPConnection") as conn:
            response = conn.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"ok":true,"browserError":"private","token":"sensitive"}'
            status = guard.service("audit")
            self.assertTrue(status["ok"] and status["browserError"])
            conn.assert_called_with("127.0.0.1", 8091, timeout=11)
            self.assertNotIn("private", json.dumps(status))
            self.assertNotIn("sensitive", json.dumps(status))
            response.status = 503
            self.assertFalse(guard.service("main")["ok"])
            response.status = 200
            response.read.return_value = b'bad json'
            self.assertFalse(guard.service("main")["ok"])
            conn.return_value.request.side_effect = TimeoutError
            self.assertFalse(guard.service("main")["ok"])


if __name__ == "__main__":
    unittest.main()
