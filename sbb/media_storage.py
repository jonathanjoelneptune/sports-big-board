"""Bound the replaceable video cache without tying playback to writable storage."""
from collections import Counter, defaultdict
from functools import wraps
import json
import os
from pathlib import Path
import re
import shutil
import time
import threading


# Only these names below the configured root are ours. Never follow a link or
# recursively delete a directory on a volume that may contain unrelated files.
_FILE = re.compile(r"([a-f0-9]{64})\.(json|head|tail|mp4|part)(?:\.(?:tmp|streamtmp|hybridtmp))?")
_CHUNKS = re.compile(r"([a-f0-9]{64})\.chunks")
_PIECE = re.compile(r"\d+\.part(?:\.tmp)?")
_GIB = 1024 ** 3


class ActiveStreams(Counter):
    """A browser can issue overlapping range requests for the same clip."""
    def __init__(self):
        super().__init__()
        self.lock = threading.RLock()

    def add(self, key):
        with self.lock:
            self[key] += 1

    def discard(self, key):
        with self.lock:
            if self[key] <= 1:
                self.pop(key, None)
            else:
                self[key] -= 1


class MediaStorage:
    def __init__(self, root, state, limit, ttl, lock, stages, full_jobs, streams, require_mount=False):
        self.root, self.state = Path(root), Path(state)
        self.limit, self.ttl = max(0, limit), max(0, ttl)
        self.lock, self.stages, self.full_jobs, self.streams = lock, stages, full_jobs, streams
        self.require_mount = require_mount
        self.pressure = self.state / ".sbb-storage-pressure"
        self.used = None
        self.evicted = 0
        self.last_error = ""
        if self._valid_root() and not require_mount:
            try:
                self.root.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                self.last_error = str(exc)

    def _valid_root(self):
        return (self.root.is_absolute() and self.root != self.root.parent
                and self.root != self.state and ".." not in self.root.parts
                and not self.root.is_symlink())

    def available(self):
        try:
            return (self._valid_root() and self.root.is_dir()
                    and (not self.require_mount or
                         (os.path.ismount(self.root) and self.root.stat().st_dev != self.state.stat().st_dev)))
        except OSError:
            return False

    def guard(self, incoming=0):
        """Keep a fifth of each disk free, with at least 1 GiB on the data disk."""
        info = {"writeEnabled": False, "writeBlockedReason": "", "storageWarning": False,
                "requireMount": self.require_mount, "maxBytes": self.limit, "ttlSeconds": self.ttl}
        try:
            if not self.available():
                info["writeBlockedReason"] = "MOUNT_MISSING" if self.require_mount else "CACHE_UNAVAILABLE"
                return info
            data = shutil.disk_usage(self.state)
            same = self.root.stat().st_dev == self.state.stat().st_dev
            cache = data if same else shutil.disk_usage(self.root)
            reserve = max(_GIB, (data.total + 4) // 5)
            room = cache.free - (reserve if same else (cache.total + 4) // 5)
            info.update(dataFreeBytes=data.free, dataReserveBytes=reserve,
                        cacheFreeBytes=cache.free, cacheHeadroomBytes=room,
                        storageWarning=data.free * 10 <= data.total * 3 or cache.free * 10 <= cache.total * 3,
                        cleanupBytes=max(0, max(_GIB // 4, cache.total // 20) - room)
                        if room <= 0 or (same and self.pressure.exists()) else 0)
            if not self.limit or not self.ttl:
                info["writeBlockedReason"] = "DISABLED"
            elif self.pressure.exists():
                info["writeBlockedReason"] = "STORAGE_PRESSURE"
            elif data.free <= reserve or room < max(1, incoming):
                info["writeBlockedReason"] = "RESERVE"
            else:
                info["writeEnabled"] = True
        except OSError as exc:
            info["writeBlockedReason"] = "STORAGE_ERROR"
            self.last_error = str(exc)
        return info

    def writable(self):
        return self.guard()["writeEnabled"]

    def protect_reads(self, cache_key):
        """Pin the entire group before looking up either metadata or payload."""
        def decorate(fn):
            @wraps(fn)
            def read(handler, media_url, *args, **kwargs):
                if not self.available():
                    return False
                key = cache_key(media_url)
                # Inventory and writes can spend seconds doing disk I/O.
                # A hit only needs exclusion from removal of its own group.
                self.streams.add(key)
                try:
                    return fn(handler, media_url, *args, **kwargs)
                finally:
                    self.streams.discard(key)
            return read
        return decorate

    def _inventory(self):
        groups = defaultdict(list)
        if not self.available():
            return groups
        for path in self.root.iterdir():
            try:
                if path.is_symlink():
                    continue
                match = _FILE.fullmatch(path.name)
                if match and path.is_file():
                    groups[match[1]].append((path, path.stat()))
                    continue
                match = _CHUNKS.fullmatch(path.name)
                if match and path.is_dir():
                    group = groups[match[1]]
                    for part in path.iterdir():
                        if _PIECE.fullmatch(part.name) and not part.is_symlink() and part.is_file():
                            group.append((part, part.stat()))
            except FileNotFoundError:
                # A writer may have published its temporary file during the scan.
                continue
        return groups

    def _scan(self, cleanup=False, incoming=0):
        info = self.guard()
        counts = dict.fromkeys(("bytesOnDisk", "metadataBytes", "chunkBytes", "chunkFiles",
                               "stagedFiles", "fullFiles", "temporaryBytes", "orphanBytes", "busyKeys"), 0)
        groups = self._inventory()
        now, candidates = time.time(), []
        for key, files in groups.items():
            busy = key in self.stages or key in self.full_jobs or key in self.streams
            counts["busyKeys"] += int(busy)
            meta = None
            recent = 0
            for path, stat in files:
                size = stat.st_size
                counts["bytesOnDisk"] += size
                recent = max(recent, stat.st_mtime)
                if path.suffix == ".json":
                    meta = path
                    counts["metadataBytes"] += size
                elif path.suffix == ".mp4":
                    counts["fullFiles"] += 1
                elif path.suffix == ".head":
                    counts["stagedFiles"] += 1
                elif path.parent != self.root and path.suffix == ".part":
                    counts["chunkFiles"] += 1
                    counts["chunkBytes"] += size
                elif path.suffix == ".part" or path.name.endswith("tmp"):
                    counts["temporaryBytes"] += size
            if not meta:
                counts["orphanBytes"] += sum(st.st_size for _, st in files)
            if not cleanup or busy:
                continue
            if meta:
                try:
                    record = json.loads(meta.read_text(encoding="utf-8"))
                    recent = float(record.get("lastAccess") or record.get("updatedAt") or recent)
                except (ValueError, TypeError, AttributeError, OSError):
                    meta = None
            candidates.append((recent if meta else 0, key, files))

        self.used = counts["bytesOnDisk"]
        if cleanup:
            # Reclaim enough space to clear the monitor's hysteresis as well
            # as enforcing the logical cache budget. Never touch busy groups.
            target = min(self.limit - incoming, self.used - info.get("cleanupBytes", 0))
            for recent, key, files in sorted(candidates):
                expired = now - recent >= self.ttl
                remove_group = expired or self.used > target
                # A reader may have arrived while inventory was running.
                # Never hold this short lock for the scan or across groups.
                with self.streams.lock:
                    if key in self.streams:
                        continue
                    for path, st in files:
                        if not (remove_group or path.name.endswith("tmp") or
                                (path.parent == self.root and path.suffix == ".part")):
                            continue
                        try:
                            path.unlink()
                            self.evicted += st.st_size
                            self.used -= st.st_size
                        except OSError as exc:
                            self.last_error = str(exc)
                    try:
                        (self.root / (key + ".chunks")).rmdir()  # only if empty
                    except OSError:
                        pass
        return {**info, **counts, "bytesOnDisk": self.used, "evictedBytes": self.evicted,
                "storageError": self.last_error}

    def summary(self):
        with self.lock:
            try:
                return self._scan()
            except OSError as exc:
                self.last_error = str(exc)
                return {**self.guard(), "storageError": self.last_error, "bytesOnDisk": None}

    def cleanup(self):
        with self.lock:
            return self._scan(cleanup=True)

    def open_temp(self, path):
        """Use exclusive creates so simultaneous range captures cannot share a file."""
        with self.lock:
            if not self.writable():
                raise OSError("Video cache unavailable")
            if path.parent != self.root:
                if path.parent.parent != self.root or path.parent.is_symlink():
                    raise OSError("Invalid media chunk directory")
                path.parent.mkdir(exist_ok=True)
            if self.used is None:
                self._scan(cleanup=True)
            return _Writer(self, path.open("xb", buffering=0))

    def publish(self, temporary, destination):
        # Keep renames atomic with respect to a concurrent size scan.
        with self.lock:
            temporary.replace(destination)

    def save_meta(self, path, payload):
        with self.lock:
            self.streams.add(path.stem)
            try:
                tmp = path.with_suffix(".json.tmp")
                with self.open_temp(tmp) as writer:
                    writer.write(payload)
                tmp.replace(path)
            finally:
                self.streams.discard(path.stem)


class _Writer:
    """Recheck free space at each block, including when the origin ignores Range."""
    def __init__(self, storage, file):
        self.storage, self.file = storage, file

    def write(self, data):
        cache = self.storage
        with cache.lock:
            size = len(data)
            if size > cache.limit or not cache.guard(size)["writeEnabled"]:
                raise OSError("Video cache reserve reached")
            # Conservative between scans: overwritten files may reclaim space.
            if cache.used + size > cache.limit:
                cache._scan(cleanup=True, incoming=size)
            if cache.used + size > cache.limit:
                raise OSError("Video cache budget exhausted by active files")
            written = self.file.write(data)
            cache.used += written
            if written != size:
                raise OSError("Short video cache write")

    def abort(self):
        try:
            self.close()
            Path(self.file.name).unlink(missing_ok=True)
        except OSError as exc:
            self.storage.last_error = str(exc)

    def close(self):
        self.file.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, value, tb):
        if exc_type:
            self.abort()
        else:
            self.close()
