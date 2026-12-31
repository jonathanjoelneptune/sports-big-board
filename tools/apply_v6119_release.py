#!/usr/bin/env python3
"""Produce the combined recovery release using the existing verified overlay chain."""
import argparse
from pathlib import Path
import subprocess
import sys
from apply_v6116_release import active_files, NEW as BASE

VERSION = "6.1.19"
ROOT = Path(__file__).resolve().parents[1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-check", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    version = ROOT / "VERSION"
    if version.read_text().strip() != VERSION:
        raise SystemExit("Unexpected recovery release version")
    arch = ROOT / "architecture" / "VERSION"
    if args.dry_run:
        print("Build", VERSION, "from", BASE)
        return
    if not arch.exists() or arch.read_text().strip() != VERSION:
        try:
            version.write_text(BASE + "\n")
            subprocess.run([sys.executable, "tools/apply_v6116_release.py", "--skip-check"],
                           cwd=ROOT, check=True)
        finally:
            version.write_text(VERSION + "\n")
        for path in active_files(ROOT):
            try:
                source = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            updated = source.replace(BASE, VERSION)
            if path.parent == ROOT / "tests":
                updated = updated.replace('("6", "1", "16")', '("6", "1", "19")')
            if updated != source:
                path.write_text(updated, encoding="utf-8")
        old = ROOT / f"CONTROLLER-REGION-MAP-v{BASE}.md"
        (ROOT / f"CONTROLLER-REGION-MAP-v{VERSION}.md").write_text(old.read_text().replace(BASE, VERSION))
        arch.write_text(VERSION + "\n")
    if not args.skip_check:
        subprocess.run([sys.executable, "tools/check_release_version.py"], cwd=ROOT, check=True)
    print("Sports Big Board", VERSION, "materialized")


if __name__ == "__main__":
    main()
