"""Skip service restarts only for byte-identical, healthy application runtimes."""
import hashlib
import json
from pathlib import Path
import sys

EXCEPTIONS = {
    "VERIFY.sh", "cloud/gcp/DEPLOY-FROM-GITHUB.sh", "cloud/vm/backup_state.py",
    "cloud/vm/maintenance_match.py", "cloud/vm/storage_preflight.py",
    "cloud/gcp/ENABLE-PRIVATE-BACKUP.sh", "cloud/vm/MOUNT-STORAGE.sh",
}


def manifest(root):
    result = {}
    for path in root.rglob("*"):
        rel = path.relative_to(root)
        if rel.parts[0] in {".github", "tests", ".git"} or "__pycache__" in rel.parts or str(rel) in EXCEPTIONS:
            continue
        if path.is_symlink():
            raise ValueError("Unexpected symbolic link")
        if path.is_file():
            result[rel] = hashlib.sha256(path.read_bytes()).digest()
    return result


def matches(old, new, work):
    version = (new / "VERSION").read_text().strip()
    for name in ("main", "audit"):
        data = json.loads((work / (name + ".json")).read_text())
        if data.get("ok") is not True or data.get("version") != version:
            return False
        if name == "audit" and (data.get("canonical") is not True or data.get("browserOwned") is not False):
            return False
    return manifest(old) == manifest(new)


if __name__ == '__main__':
    sys.exit(0 if matches(*map(Path, sys.argv[1:])) else 1)
