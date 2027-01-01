#!/usr/bin/env python3
"""Build 6.1.27–6.1.29 from the preceding release overlay."""
import argparse
from pathlib import Path
import subprocess
import sys
import textwrap
from apply_v6126_release import active_files, VERSION as BASE

VERSION = "6.1.29"
ROOT = Path(__file__).resolve().parents[1]


def support_standby():
    # Apply after the older overlays finish generating registration code.
    # The standby imports the real GET handlers but never starts another
    # set of discovery, audit, repair or snapshot workers.
    package = ROOT / "sbb" / "__init__.py"
    text = package.read_text()
    start = text.index("\nbootstrap()")
    package.write_text(text[:start] + """
import os
if os.environ.get("SBB_RELEASE_STANDBY") != "1":
""" + textwrap.indent(text[start+1:], "    "))
    path = ROOT / "media_audit_service.py"
    text = path.read_text()
    start = text.index('_spawn_workers("service start")')
    end = text.index("ROLLING_COORDINATOR.start()", start) + len("ROLLING_COORDINATOR.start()")
    text = text[:start] + """if STANDBY:
    REPAIR_ENGINES = []
    ROLLING_COORDINATOR = None
    STARTUP_RECOVERY["state"] = "STANDBY"
else:
""" + textwrap.indent(text[start:end], "    ") + text[end:]
    if "DB_WRITER.start()" not in text:
        raise SystemExit("Cannot identify Media Audit writer")
    text = text.replace("DB_WRITER.start()", """STANDBY = os.environ.get("SBB_RELEASE_STANDBY") == "1"
if not STANDBY:
    DB_WRITER.start()""", 1)
    path.write_text(text)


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
            subprocess.run([sys.executable, "tools/apply_v6126_release.py", "--skip-check"],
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
                updated = updated.replace('("6", "1", "26")', '("6", "1", "29")')
            if updated != source:
                path.write_text(updated, encoding="utf-8")
        support_standby()
        old = ROOT / f"CONTROLLER-REGION-MAP-v{BASE}.md"
        (ROOT / f"CONTROLLER-REGION-MAP-v{VERSION}.md").write_text(old.read_text().replace(BASE, VERSION))
        arch.write_text(VERSION + "\n")
    if not args.skip_check:
        subprocess.run([sys.executable, "tools/check_release_version.py"], cwd=ROOT, check=True)
    print("Sports Big Board", VERSION, "materialized")


if __name__ == "__main__":
    main()
