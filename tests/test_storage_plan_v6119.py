"""Offline GCE plan replay and quiesced cleanup of disposable local fixtures."""
from contextlib import closing
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from cloud.gcp import prepare_storage as plan
from cloud.vm import storage_preflight as preflight


class CloudPlanTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.snapshots = {}
        self.disks = {}
        self.vm = {"selfLink": "test/instances/" + plan.VM, "disks": []}
        for name, size in ((plan.VM, 20), (plan.DATA, 30)):
            self.disk(name, size)
            self.attach(name)
        self.disks[plan.DATA]["resourcePolicies"] = ["test/policies/" + plan.POLICY]
        for patcher in (patch.dict(os.environ, SBB_PROJECT_ID=plan.PROJECT, SBB_ZONE=plan.ZONE,
                                   SBB_VM_NAME=plan.VM),
                        patch.object(plan, "api", self.api),
                        patch.object(plan.subprocess, "run", side_effect=AssertionError("no CLI allowed"))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def disk(self, name, size):
        self.disks[name] = dict(name=name, id=str(len(self.disks)+1), sizeGb=str(size), users=[],
                                status="READY", selfLink="test/disks/" + name, labels={})

    def attach(self, name):
        self.disks[name]["users"] = [self.vm["selfLink"]]
        self.vm["disks"].append(dict(boot=name == plan.VM, deviceName=name, source=self.disks[name]["selfLink"]))

    def snapshot(self, source, days=0):
        return dict(status="READY", sourceDiskId=self.disks[source]["id"],
                    creationTimestamp=(datetime.now(timezone.utc)-timedelta(days=days)).isoformat())

    def api(self, kind, action, name, *args):
        self.calls.append((kind, action, name))
        if action == "describe":
            if kind == "instances":
                return deepcopy(self.vm)
            if kind == "resource-policies":
                return {"snapshotSchedulePolicy": {"retentionPolicy": {"maxRetentionDays": 7},
                                                    "schedule": {"dailySchedule": {"daysInCycle": 1}}}}
            data = {"disks": self.disks, "snapshots": self.snapshots}[kind]
            if name not in data:
                raise FileNotFoundError(name)
            return deepcopy(data[name])
        if (kind, action) == ("snapshots", "create"):
            self.assertNotIn(name, self.snapshots)
            self.snapshots[name] = self.snapshot(args[args.index("--source-disk")+1])
        elif (kind, action) == ("disks", "resize"):
            self.disks[name]["sizeGb"] = args[args.index("--size")+1].removesuffix("GB")
        elif (kind, action) == ("disks", "create"):
            self.assertEqual(name, plan.MEDIA)
            self.assertIn("--size=20GB", args)
            self.disk(name, 20)
            self.disks[name]["labels"]["sbb-purpose"] = "disposable-media"
        elif (kind, action) == ("instances", "attach-disk"):
            self.assertEqual(args[args.index("--disk")+1], plan.MEDIA)
            self.attach(plan.MEDIA)
        else:
            self.fail(f"Unexpected cloud command {kind} {action}")
        return {}

    def test_both_snapshots_verified_before_resize_then_no_duplicate_resize(self):
        self.assertEqual(plan.plan(), "new")
        writes = [call for call in self.calls if call[1] != "describe"]
        self.assertEqual(len(self.snapshots), 2)
        first_growth = next(i for i, call in enumerate(self.calls) if call[1] == "resize")
        for snap in self.snapshots:
            created = self.calls.index(("snapshots", "create", snap))
            self.assertIn(("snapshots", "describe", snap), self.calls[created+1:first_growth])
        self.assertEqual(sum(c[1] == "resize" for c in writes), 2)
        self.assertEqual(self.disks[plan.DATA]["sizeGb"], "50")
        self.assertEqual(self.disks[plan.VM]["sizeGb"], "30")
        self.calls.clear()
        self.assertEqual(plan.plan(), "existing")
        self.assertTrue(all(c[1] == "describe" for c in self.calls))

    def test_wrong_attachment(self):
        for location in ("test/disks/unexpected", "different-project/disks/" + plan.DATA):
            with self.subTest(location=location):
                self.vm["disks"][1]["source"] = location
                with self.assertRaises(RuntimeError):
                    plan.plan()
                self.assertFalse(any(c[1] != "describe" for c in self.calls))

    def test_snapshot_creation_denied_blocks_both_resizes(self):
        def deny_root(kind, action, name, *args):
            if kind == "snapshots" and action == "create" and name == plan.VM+"-before-sbb-6119":
                raise plan.Unavailable("permission denied")
            return self.api(kind, action, name, *args)
        with patch.object(plan, "api", deny_root), self.assertRaises(plan.Unavailable):
            plan.plan()
        self.assertFalse(any(c[1] == "resize" for c in self.calls))

    def test_unconfirmed_resize_fails_before_second_disk(self):
        def ignore_resize(kind, action, name, *args):
            if kind == "disks" and action == "resize":
                self.calls.append((kind, action, name))
                return {}
            return self.api(kind, action, name, *args)
        with patch.object(plan, "api", ignore_resize), self.assertRaises(RuntimeError):
            plan.plan()
        self.assertEqual([c[2] for c in self.calls if c[1] == "resize"], [plan.DATA])

    def test_fresh_ready_snapshots_reused(self):
        for name in (plan.VM, plan.DATA):
            self.snapshots[name+"-before-sbb-6119"] = self.snapshot(name)
        plan.plan()
        self.assertFalse(any(c[:2] == ("snapshots", "create") for c in self.calls))

    def test_failed_or_wrong_volume_snapshot_stops_resize(self):
        for bad in (dict(status="FAILED"), dict(sourceDiskId="unknown")):
            with self.subTest(bad=bad):
                self.snapshots[plan.DATA+"-before-sbb-6119"] = {**self.snapshot(plan.DATA), **bad}
                with self.assertRaises(RuntimeError):
                    plan.plan()
                self.assertFalse(any(c[1] == "resize" for c in self.calls))

    def test_old_snapshot_cannot_authorize_resize(self):
        self.snapshots[plan.DATA+"-before-sbb-6119"] = self.snapshot(plan.DATA, days=90)
        with self.assertRaises(RuntimeError):
            plan.plan()
        self.assertFalse(any(c[1] == "resize" for c in self.calls))

    def test_unrelated_media_disk_never_attached(self):
        self.disk(plan.MEDIA, 20)
        with self.assertRaises(RuntimeError):
            plan.plan()
        self.assertFalse(any(c[1] != "describe" for c in self.calls))


class PreflightTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name).resolve()
        self.root = self.state / "cache" / "media-v2529"
        self.root.mkdir(parents=True)
        self.db = self.root.parent / "history.sqlite3"
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("CREATE TABLE history_catalog_meta (key text, value text)")
            conn.execute("INSERT INTO history_catalog_meta VALUES ('test', 'protected')")
            conn.commit()
        self.chunk = self.root / ("a"*64+".chunks") / "00002.part"
        self.chunk.parent.mkdir()
        self.chunk.write_bytes(b"disposable")
        self.usage = SimpleNamespace(total=50*preflight.GIB, free=20*preflight.GIB)
        self.units = {}
        for patcher in (patch.object(preflight, "STATE", self.state),
                        patch.object(preflight.shutil, "disk_usage", return_value=self.usage),
                        patch.object(preflight.os.path, "ismount", side_effect=lambda p: p == self.state),
                        patch.object(preflight.subprocess, "check_output", side_effect=self.systemctl),
                        patch.object(sys, "argv", ["storage_preflight.py", "--dedicated"])):
            patcher.start()
            self.addCleanup(patcher.stop)

    def systemctl(self, command, **kwargs):
        self.assertEqual(command[:2], ["systemctl", "show"])
        return self.units.get(command[2], "inactive") + "\n"

    def test_quiesced_trim_preserves_catalog_wal_and_foreign_files(self):
        foreign = self.root / "unrelated.mp4"
        foreign.write_bytes(b"keep")
        link = self.root / ("b"*64+".mp4")
        link.symlink_to(self.db)
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("INSERT INTO history_catalog_meta VALUES ('test', 'wal')")
            conn.commit()
            wal = self.db.with_name(self.db.name+"-wal")
            before = self.db.read_bytes(), wal.read_bytes()
            preflight.main()
            self.assertFalse(self.chunk.exists())
            self.assertEqual((self.db.read_bytes(), wal.read_bytes()), before)
            self.assertTrue(link.is_symlink())
            self.assertEqual(foreign.read_bytes(), b"keep")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM history_catalog_meta").fetchone(), (2,))

    def test_all_writers_must_stop_first(self):
        for unit in ("sports-big-board", "sports-big-board-media-audit", "sports-big-board-backup"):
            with self.subTest(unit=unit):
                self.units = {unit: "active"}
                with self.assertRaisesRegex(RuntimeError, "writer"):
                    preflight.main()
                self.assertTrue(self.chunk.exists())

    def test_wrong_volume_and_symlink_abort_before_trim(self):
        with patch.object(preflight.os.path, "ismount", return_value=False):
            with self.assertRaises(RuntimeError):
                preflight.main()
        original = self.db.rename(self.state / "actual.sqlite3")
        self.db.symlink_to(original)
        with self.assertRaises(RuntimeError):
            preflight.main()
        self.assertTrue(self.chunk.exists())
        self.assertTrue(original.is_file())

    def test_corrupt_catalog_fails_without_replacing_it(self):
        damaged = b"bad!" * 2048
        self.db.write_bytes(damaged)
        with self.assertRaises((RuntimeError, sqlite3.DatabaseError)):
            preflight.main()
        self.assertEqual(self.db.read_bytes(), damaged)

    def test_insufficient_headroom_blocks_release(self):
        self.usage.free = 9 * preflight.GIB
        with self.assertRaisesRegex(RuntimeError, "headroom"):
            preflight.main()

    def test_failed_trim_is_reported(self):
        with patch.object(Path, "unlink", side_effect=PermissionError("read-only")):
            with self.assertRaisesRegex(RuntimeError, "budget"):
                preflight.main()
        self.assertTrue(self.chunk.exists())


if __name__ == "__main__":
    unittest.main()
