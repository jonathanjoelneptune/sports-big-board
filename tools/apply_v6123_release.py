#!/usr/bin/env python3
"""Produce the combined discovery, ticker, performance and certification release using the existing verified overlay chain."""
import argparse
import re
from pathlib import Path
import subprocess
import sys
from apply_v6119_release import active_files, VERSION as BASE

VERSION = "6.1.23"
ROOT = Path(__file__).resolve().parents[1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-check", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    version = ROOT / "VERSION"
    if version.read_text().strip() != VERSION:
        raise SystemExit("Unexpected board release version")
    arch = ROOT / "architecture" / "VERSION"
    if args.dry_run:
        print("Build", VERSION, "from", BASE)
        return
    if not arch.exists() or arch.read_text().strip() != VERSION:
        try:
            version.write_text(BASE + "\n")
            subprocess.run([sys.executable, "tools/apply_v6119_release.py", "--skip-check"],
                           cwd=ROOT, check=True)
        finally:
            version.write_text(VERSION + "\n")
        for path in active_files(ROOT):
            try:
                source = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            # Early overlays matched 6.1.1 inside 6.1.10 through 6.1.19.
            # Restore those module labels before stamping the release identity.
            source = re.sub(re.escape(BASE) + r"([0-9])\b", r"6.1.1\1", source)
            updated = re.sub(re.escape(BASE) + r"(?!\d)", VERSION, source)
            if path.parent == ROOT / "tests":
                updated = updated.replace('("6", "1", "19")', '("6", "1", "23")')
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
