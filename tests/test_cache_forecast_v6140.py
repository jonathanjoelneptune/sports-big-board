"""Exercise the local guard without touching installed services or real mounts."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("guard", ROOT / "cloud/vm/health_guard.py")
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)
GIB = guard.GIB
ALERT = "CACHE_RESERVE_WITHIN_7D"


class CacheForecast(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.cache = base / "cache"
        self.cache.mkdir()
        self.env = base / "cache.env"
        self.config = (f"SBB_MEDIA_CACHE_DIR={self.cache}\nSBB_MEDIA_CACHE_REQUIRE_MOUNT=1\n"
                       "SBB_MEDIA_CACHE_MAX_BYTES=12884901888\nSBB_MEDIA_CACHE_TTL=86400\n")
        self.env.write_text(self.config)
        self.env.chmod(0o600)
        paths = patch.multiple(guard, CACHE=self.cache, CACHE_ENV=self.env)
        paths.start()
        self.addCleanup(paths.stop)
        self.history = {}

    def test_only_exact_local_budget_on_the_expected_mount(self):
        self.assertEqual(guard.cache_limit(), 12 * GIB)
        for bad in (self.config.replace(str(self.cache), "/other"),
                    self.config.replace("MOUNT=1", "MOUNT=0"), self.config.replace("86400", "0"),
                    self.config.replace("12884901888", "12GiB"),
                    self.config + "SBB_MEDIA_CACHE_MAX_BYTES=1\n"):
            self.env.write_text(bad)
            self.assertIsNone(guard.cache_limit())
        self.env.unlink()
        self.assertIsNone(guard.cache_limit())
        target = self.env.parent / "other"
        target.write_text(self.config)
        self.env.symlink_to(target)
        self.assertIsNone(guard.cache_limit())

    def test_count_only_the_managed_inventory_and_stop_at_the_scan_bound(self):
        key = "a" * 64
        chunks = self.cache / (key + ".chunks")
        chunks.mkdir()
        managed = [self.cache / (key + ext) for ext in (".mp4", ".json", ".part.streamtmp")]
        managed += [chunks / "00001.part", chunks / "00002.part.tmp"]
        for f in managed + [self.cache / "unrelated.mp4", chunks / "other.part"]:
            f.write_bytes(b"x" * 137)
        self.assertEqual(guard.managed_media(), (137 * len(managed), sum(f.stat().st_blocks*512 for f in managed)))
        with patch.object(guard, "CACHE_SCAN_LIMIT", 2):
            self.assertIsNone(guard.managed_media())
        with patch.object(guard.time, "monotonic", side_effect=[0, 2]):
            self.assertIsNone(guard.managed_media())
        (self.cache / ("c"*64 + ".chunks")).symlink_to(chunks)
        self.assertIsNone(guard.managed_media())

    def tick(self, hour, free, usage, pressure=False):
        disks = {k: dict(mounted=True, totalBytes=20*GIB, freeBytes=free,
                         pressure=pressure, reserveBytes=4*GIB) for k in ("state", "root", "cache")}
        alerts = []
        with patch.object(guard, "managed_media", return_value=usage) as scan:
            hourly = guard.forecast(int(hour*3600), self.history, disks, alerts)
        self.history = dict(disks=disks, hourly=hourly)
        return disks["cache"], alerts, scan.call_count

    def test_bounded_media_growth_only_changes_cache_forecast(self):
        self.tick(0, 11*GIB, (8*GIB, 8*GIB))
        row, alerts, calls = self.tick(2, 9*GIB, (10*GIB, 10*GIB))
        self.assertEqual(calls, 1)
        self.assertEqual(row["growthBytesPerDay"], 24*GIB)
        self.assertEqual(row["unmanagedGrowthBytesPerDay"], 0)
        self.assertEqual(row["managedLimitBytes"], 12*GIB)
        self.assertIsNone(row["hoursToReserve"])
        self.assertCountEqual(alerts, ["ROOT_RESERVE_WITHIN_7D", "STATE_RESERVE_WITHIN_7D"])
        self.assertEqual(self.tick(2.5, 9*GIB, None)[2], 0)
        self.env.unlink()
        self.assertIn(ALERT, self.tick(2.6, 9*GIB, None)[1])

    def test_growth_outside_media_can_exhaust_remaining_room(self):
        self.tick(0, 11*GIB, (8*GIB, 8*GIB))
        row, alerts, _ = self.tick(2, 9*GIB-GIB//4, (10*GIB, 10*GIB))
        self.assertEqual(row["unmanagedGrowthBytesPerDay"], 3*GIB)
        self.assertEqual(row["hoursToReserve"], 22)
        self.assertIn(ALERT, alerts)

    def test_eviction_cannot_hide_unmanaged_growth(self):
        self.tick(0, 9*GIB, (10*GIB, 10*GIB))
        row, alerts, _ = self.tick(2, 9*GIB, (8*GIB, 8*GIB))
        self.assertEqual(row["hoursToReserve"], 1)
        self.assertIn(ALERT, alerts)

    def test_unknown_or_unsafe_capacity_preserves_linear_warning(self):
        for usage in (None, (13*GIB, 13*GIB), (10*GIB, 8*GIB), (10*GIB, 12*GIB)):
            self.history = {}
            self.tick(0, 11*GIB, (8*GIB, 8*GIB))
            self.assertIn(ALERT, self.tick(2, 9*GIB, usage)[1])
        self.history = {}
        self.tick(0, 7*GIB, (8*GIB, 8*GIB))
        row, alerts, _ = self.tick(2, 5*GIB, (10*GIB, 10*GIB))
        self.assertEqual(row["hoursToReserve"], 1)
        self.assertIn(ALERT, alerts)
        row, _, calls = self.tick(3, 4*GIB, None, pressure=True)
        self.assertTrue(row["pressure"])
        self.assertEqual(calls, 0)

    def test_legacy_history_and_new_limits_need_fresh_evidence(self):
        self.tick(0, 11*GIB, None)
        self.assertIn(ALERT, self.tick(2, 9*GIB, (10*GIB, 10*GIB))[1])
        self.assertNotIn(ALERT, self.tick(4, 8*GIB, (11*GIB, 11*GIB))[1])
        self.env.write_text(self.config.replace("12884901888", str(13*GIB)))
        self.assertIn(ALERT, self.tick(5, 8*GIB, (11*GIB, 11*GIB))[1])

    def test_weekly_history_fits_guard_file_and_original_reader(self):
        for hour in range(180):
            self.tick(500000 + hour, 9*GIB, (10*GIB, 10*GIB))
        series = self.history["hourly"]
        self.assertEqual(len(series["managedMedia"]), 169)
        for key in ("root", "state", "cache"):
            self.assertEqual(len([(t, b) for t, b in series[key]]), 169)
        # Leave space below the guard's 64 KiB limit for restart budgets, CPU
        # and service history. Use full timestamps in the size calculation.
        self.assertLess(len(json.dumps(self.history)), 40*1024)


if __name__ == "__main__":
    unittest.main()
