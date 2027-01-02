"""Offline regression checks for quota, lifetime, active reads and stream fallback."""
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
MIB = 1024 * 1024
URL = "https://www.mlb.com/fixture.mp4"


class Reply(io.BytesIO):
    def __init__(self, payload):
        super().__init__(payload)
        self.headers = {"Content-Length": str(len(payload)), "Content-Type": "video/mp4"}
        self.status = 200


def request():
    return SimpleNamespace(path="/api/media?" + urlencode({"url": URL}), headers={}, wfile=io.BytesIO(),
                           send_header=lambda *_: None, end_headers=lambda: None, send_response=lambda *_: None)


class MediaStorageChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global s
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        with patch.dict(os.environ, SBB_STATE_DIR=folder.name, SBB_MEDIA_CACHE_DIR="",
                        SBB_MEDIA_CACHE_REQUIRE_MOUNT="0", SBB_CANONICAL_SHADOW_ENABLED="0"):
            import server as s

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.cache = self.root / "cache"
        self.cache.mkdir()
        self.storage = s.MEDIA_STORAGE
        self.patch(s, "MEDIA_FILE_CACHE_DIR", self.cache)
        for attr, value in dict(root=self.cache, limit=MIB, ttl=86400, used=None, require_mount=False,
                                state=self.root, pressure=self.root / ".sbb-storage-pressure").items():
            self.patch(self.storage, attr, value)
        self.patch(s, "_history_playback_suspended", lambda: False)
        self.patch(shutil, "disk_usage", lambda _: SimpleNamespace(total=10**10, free=8*10**9))
        self.paths = s._media_cache_paths(URL)

    def patch(self, obj, name, value):
        context = patch.object(obj, name, value)
        context.start()
        self.addCleanup(context.stop)

    def fixture(self, url=URL, age=0, size=64):
        p = s._media_cache_paths(url)
        p["head"].write_bytes(b"H"*size)
        p["meta"].write_text(json.dumps(dict(url=url, lastAccess=time.time()-age, total=size, headEnd=size-1)))
        return p

    def test_previous_leak_and_repeat_cleanup(self):
        p = self.fixture(age=90000, size=65536)
        for i in range(2):
            s._media_chunk_path(p, i).write_bytes(b"C"*MIB)
        summary = s._media_cache_summary()
        self.assertEqual(summary["chunkFiles"], 2)
        self.assertEqual(summary["chunkBytes"], 2*MIB)
        self.assertEqual(summary["bytesOnDisk"], 2*MIB + 65536 + p["meta"].stat().st_size)
        for _ in range(2):
            s._media_cache_cleanup()
            self.assertEqual(s._media_cache_summary()["bytesOnDisk"], 0)
            self.assertEqual(list(self.cache.iterdir()), [])

    def test_orphans_temporaries_and_foreign_files(self):
        p = self.paths
        s._media_chunk_path(p, 3).write_bytes(b"ab")
        for ext in [".json.tmp", ".head.tmp", ".part", ".mp4.streamtmp", ".mp4.hybridtmp"]:
            p["meta"].with_suffix(ext).write_bytes(b"x")
        foreign = self.cache / "catalog.sqlite3"
        foreign.write_bytes(b"keep")
        (self.cache / ("a"*64 + ".chunks")).symlink_to(self.root, target_is_directory=True)
        (self.root / "00001.part").write_bytes(b"keep")
        summary = s._media_cache_summary()
        self.assertEqual(summary["orphanBytes"], 7)
        self.assertEqual(summary["temporaryBytes"], 5)
        s._media_cache_cleanup()
        self.assertEqual(s._media_cache_summary()["bytesOnDisk"], 0)
        self.assertEqual(foreign.read_bytes(), b"keep")
        self.assertEqual((self.root / "00001.part").read_bytes(), b"keep")

    def test_lru_and_busy_pins(self):
        old = self.fixture(age=100, size=600000)
        new = self.fixture(URL+"?new", size=600000)
        s._media_cache_cleanup()
        self.assertFalse(old["head"].exists())
        self.assertTrue(new["head"].exists())
        self.storage.limit = 1
        key = new["key"]
        for jobs in (self.storage.stages, self.storage.full_jobs):
            jobs[key] = True
            try:
                s._media_cache_cleanup()
                self.assertTrue(new["head"].exists())
            finally:
                del jobs[key]
        self.storage.streams.add(key)
        self.storage.streams.add(key)
        self.storage.streams.discard(key)
        try:
            s._media_cache_cleanup()
            self.assertTrue(new["head"].exists())
        finally:
            self.storage.streams.discard(key)
        s._media_cache_cleanup()
        self.assertFalse(new["head"].exists())

    def test_cleanup_during_cached_read(self):
        p = self.fixture(age=90000)
        handler = request()
        def start_response(*_):
            s._media_cache_cleanup()
            self.assertTrue(p["head"].exists())
        handler.send_response = start_response
        self.assertTrue(s._media_cache_serve(handler, URL, "bytes=0-63"))
        self.assertEqual(handler.wfile.getvalue(), b"H"*64)
        self.assertNotIn(p["key"], self.storage.streams)

    def test_cache_hit_completes_while_disk_inventory_is_blocked(self):
        from concurrent.futures import ThreadPoolExecutor
        self.fixture()
        scanning, release = threading.Event(), threading.Event()
        original = self.storage._inventory

        def inventory():
            scanning.set()
            release.wait(5)
            return original()

        handler = request()
        with patch.object(self.storage, "_inventory", inventory), ThreadPoolExecutor(2) as pool:
            scan = pool.submit(self.storage.summary)
            try:
                self.assertTrue(scanning.wait(2))
                hit = pool.submit(s._media_cache_serve, handler, URL, "bytes=0-63")
                self.assertTrue(hit.result(timeout=2))
                self.assertEqual(handler.wfile.getvalue(), b"H"*64)
            finally:
                release.set()
            scan.result(timeout=2)

    def test_reader_arriving_after_inventory_is_protected(self):
        p = self.fixture(age=90000)
        key = p["key"]
        def pin_during_sort(rows):
            self.storage.streams.add(key)
            return sorted(rows)
        try:
            with patch("sbb.media_storage.sorted", pin_during_sort, create=True):
                s._media_cache_cleanup()
            self.assertTrue(p["head"].exists())
        finally:
            self.storage.streams.discard(key)
        s._media_cache_cleanup()
        self.assertFalse(p["head"].exists())

    def test_read_completion_preserves_newer_full_publication(self):
        p = self.fixture(age=120)
        handler = request()
        def promote(*_):
            p["full"].write_bytes(b"F"*64)
            p["meta"].write_text(json.dumps(dict(url=URL, lastAccess=1, total=64, fullReady=True)))
        handler.end_headers = promote
        self.assertTrue(s._media_cache_serve(handler, URL, "bytes=0-63"))
        self.assertTrue(json.loads(p["meta"].read_bytes())["fullReady"])

    def test_reserve_and_sentinel(self):
        self.patch(shutil, "disk_usage", lambda _: SimpleNamespace(total=10**10, free=2*10**9))
        self.assertEqual(self.storage.guard()["writeBlockedReason"], "RESERVE")
        self.assertFalse(s.schedule_media_cache_prepare(URL))
        self.patch(shutil, "disk_usage", lambda _: SimpleNamespace(total=2*10**9, free=10**9))
        self.assertFalse(self.storage.writable())
        self.patch(shutil, "disk_usage", lambda _: SimpleNamespace(total=10**10, free=3*10**9))
        self.assertTrue(self.storage.guard()["storageWarning"])
        self.assertTrue(self.storage.writable())
        with self.storage.open_temp(self.paths["tmp"]) as writer:
            writer.write(b"ok")
            self.storage.pressure.touch()
            with self.assertRaises(OSError):
                writer.write(b"more")
        self.assertEqual(self.paths["tmp"].read_bytes(), b"ok")

    def test_direct_fallback_if_mount_missing_or_full(self):
        for reason in ("missing", "sentinel", "budget"):
            with self.subTest(reason=reason):
                self.storage.require_mount = reason == "missing"
                if reason == "sentinel":
                    self.storage.pressure.touch()
                else:
                    self.storage.pressure.unlink(missing_ok=True)
                self.storage.limit = 4 if reason == "budget" else MIB
                handler = request()
                with patch.object(s, "urlopen", return_value=Reply(b"12345678")):
                    s.Handler.do_GET(handler)
                self.assertEqual(handler.wfile.getvalue(), b"12345678")
                self.assertEqual(list(self.cache.iterdir()), [])
                self.assertFalse(self.storage.streams)

    def test_disk_pressure_evicts_idle_before_hitting_reserve(self):
        self.fixture()
        self.patch(shutil, "disk_usage", lambda _: SimpleNamespace(total=10**10, free=2*10**9))
        s._media_cache_cleanup()
        self.assertEqual(s._media_cache_summary()["bytesOnDisk"], 0)

    def test_cache_write_error_mid_stream_still_returns_complete_video(self):
        # 256 KiB responses are written incrementally. The second block hits the cap.
        self.storage.limit = 300000
        handler = request()
        with patch.object(s, "urlopen", return_value=Reply(b"x"*500000)):
            s.Handler.do_GET(handler)
        self.assertEqual(handler.wfile.getvalue(), b"x"*500000)
        self.assertEqual(list(self.cache.iterdir()), [])

    def test_hybrid_joins_cached_chunk_and_origin(self):
        self.patch(s, "MEDIA_FILE_CACHE_CHUNK_BYTES", 4)
        p = self.paths
        p["head"].write_bytes(b"head")
        s._media_chunk_path(p, 1).write_bytes(b"part")
        p["meta"].write_text(json.dumps(dict(url=URL, total=12, headStart=0, headEnd=3)))
        handler = request()
        with patch.object(s, "urlopen", return_value=Reply(b"tail")):
            self.assertTrue(s._media_cache_serve_hybrid_head(handler, URL, "bytes=0-"))
        self.assertEqual(handler.wfile.getvalue(), b"headparttail")
        self.assertEqual(p["full"].read_bytes(), b"headparttail")

    def test_reuse_streamed_file_and_enforce_cap(self):
        for expected in (1, 0):
            handler = request()
            with patch.object(s, "urlopen", return_value=Reply(b"bytes")) as upstream:
                s.Handler.do_GET(handler)
            self.assertEqual(handler.wfile.getvalue(), b"bytes")
            self.assertEqual(upstream.call_count, expected)
        self.assertTrue(self.paths["full"].is_file())
        self.assertLessEqual(s._media_cache_summary()["bytesOnDisk"], MIB)


if __name__ == "__main__":
    unittest.main()
