#!/usr/bin/env python3
"""Build hosted discovery, playback and roundups on the reliability candidate."""
import argparse
from pathlib import Path
import subprocess
import sys
from apply_v6132_release import active_files, VERSION as BASE

VERSION = "6.1.35"
ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-check", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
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
            subprocess.run([sys.executable, "tools/apply_v6132_release.py", "--skip-check"],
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
                updated = updated.replace('("6", "1", "32")', '("6", "1", "35")')
            if updated != source:
                path.write_text(updated, encoding="utf-8")
        # The core module still advertised the version from before the release chain.
        core = ROOT / "core-model.js"
        core.write_text(core.read_text().replace("SBB_CORE=Object.freeze({version:'5.1.19'",
                                                 "SBB_CORE=Object.freeze({version:'" + VERSION + "'"))
        old = ROOT / f"CONTROLLER-REGION-MAP-v{BASE}.md"
        (ROOT / f"CONTROLLER-REGION-MAP-v{VERSION}.md").write_text(old.read_text().replace(BASE, VERSION))
        arch.write_text(VERSION + "\n")
    if not args.skip_check:
        subprocess.run([sys.executable, "tools/check_release_version.py"], cwd=ROOT, check=True)
    print("Sports Big Board", VERSION, "materialized")


if __name__ == "__main__":
    main()
