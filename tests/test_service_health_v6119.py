"""Offline public health checks using synthetic HTTP responses."""
from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("monitor", ROOT / "tools/check_service_health.py")
monitor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(monitor)
BASE = "https://board.invalid"
NOW = 1800000000


class Monitor(unittest.TestCase):
    def setUp(self):
        self.rows = {
            BASE + "/api/status": dict(ok=True, version="6.1.19"),
            BASE + "/api/health/ready": dict(ok=True, monitor="healthy", checkedAt=NOW,
                auditReady=True, backupHealthy=True, offsiteVerified=True, storagePressure=False),
            BASE + "/api/media-audit/status": dict(ok=True),
            monitor.TICKER: dict(generatedAt=self.timestamp(3600)),
        }

    def timestamp(self, age):
        return datetime.fromtimestamp(NOW - age, timezone.utc).isoformat().replace("+00:00", "Z")

    def check(self):
        return monitor.check(BASE + "/", "6.1.19", NOW, read=self.rows.__getitem__)

    def test_production_ticker_and_boundary(self):
        self.assertTrue(monitor.TICKER.startswith("https://raw.githubusercontent.com/"))
        self.assertTrue(monitor.TICKER.endswith("/main/data/sports-ticker.json"))
        self.assertTrue(self.check()["ok"])
        self.rows[monitor.TICKER]["generatedAt"] = self.timestamp(3601)
        self.assertEqual(self.check()["alerts"], ["TICKER_STALE"])

    def test_clock_invalid(self):
        for stamp in ("bad", "2026-11-01", None, self.timestamp(-900)):
            self.rows[monitor.TICKER]["generatedAt"] = stamp
            self.assertFalse(self.check()["ok"])

    def test_mismatched_release_and_unverified_remote(self):
        self.rows[BASE + "/api/status"]["version"] = "old"
        self.rows[BASE + "/api/health/ready"].update(offsiteVerified=False, checkedAt=NOW - 181)
        self.assertEqual(self.check()["alerts"], ["VERSION_MISMATCH", "GUARD_STALE", "BACKUP_UNVERIFIED"])

    def test_guard_and_audit_must_be_healthy(self):
        self.rows[BASE + "/api/health/ready"].update(monitor="degraded", auditReady=False, storagePressure=True)
        self.rows[BASE + "/api/media-audit/status"]["storageReadError"] = "sensitive"
        self.assertEqual(self.check()["alerts"], ["GUARD_UNHEALTHY", "STORAGE_PRESSURE", "AUDIT_NOT_READY", "AUDIT_UNHEALTHY"])

    def test_outage_does_not_hide_ticker_or_leak_details(self):
        def fail(url):
            raise TimeoutError("sensitive " + url)
        result = monitor.check(BASE, "6.1.19", NOW, read=fail)
        self.assertEqual(len(result["alerts"]), 4)
        self.assertNotIn("sensitive", json.dumps(result))
        self.assertNotIn(BASE, json.dumps(result))

    def test_no_redirect_or_credential_forwarding_and_bounded_read(self):
        with patch.object(monitor.http.client, "HTTPSConnection") as client:
            for url in ("http://board.invalid", "https://auth@board.invalid"):
                with self.assertRaises(ValueError):
                    monitor.fetch(url)
            client.assert_not_called()
            res = client.return_value.getresponse.return_value
            res.status = 302
            with self.assertRaises(ValueError):
                monitor.fetch(BASE + "/api/status")
            res.status = 200
            res.read.return_value = b'{"ok":true}'
            self.assertTrue(monitor.fetch(BASE + "/api/status")["ok"])
            res.read.assert_called_once_with(monitor.LIMIT + 1)
            self.assertEqual(client.call_args.kwargs["timeout"], 7)


if __name__ == "__main__":
    unittest.main()
