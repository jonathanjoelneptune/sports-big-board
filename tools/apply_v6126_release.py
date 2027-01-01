#!/usr/bin/env python3
"""Stamp 6.1.24–6.1.26 on the verified 6.1.23 source overlay."""
import argparse
from pathlib import Path
import subprocess
import sys
from apply_v6123_release import active_files, VERSION as BASE

VERSION = "6.1.26"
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
            subprocess.run([sys.executable, "tools/apply_v6123_release.py", "--skip-check"],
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
                updated = updated.replace('("6", "1", "23")', '("6", "1", "26")')
            if updated != source:
                path.write_text(updated, encoding="utf-8")
        # The historical audit overlay assembles multiple workers. Stop
        # accepting first, drain requests, then retire the database writer.
        audit = ROOT / "media_audit_service.py"
        text = audit.read_text()
        first = text.index('    def shutdown(_sig, _frame):')
        last = text.index('    signal.signal(signal.SIGTERM', first)
        text = text[:first] + """    def shutdown(_sig, _frame):
        stop.set()
        threading.Thread(target=server.shutdown, daemon=True).start()
""" + text[last:]
        text = text.replace('    try: server.serve_forever(poll_interval=0.5)\n    finally:\n',
                            '    try: server.serve_forever(poll_interval=0.1)\n    finally:\n        server.server_close()\n')
        text = text.replace('DB_WRITER.stop(); STATUS_CACHE.stop(); server.server_close()', 'DB_WRITER.stop(); STATUS_CACHE.stop()')
        if 'server.server_close()\n        _retire_workers("service close")' not in text:
            raise RuntimeError("Missing graceful Media Audit shutdown")
        audit.write_text(text)
        old = ROOT / f"CONTROLLER-REGION-MAP-v{BASE}.md"
        (ROOT / f"CONTROLLER-REGION-MAP-v{VERSION}.md").write_text(old.read_text().replace(BASE, VERSION))
        arch.write_text(VERSION + "\n")
    if not args.skip_check:
        subprocess.run([sys.executable, "tools/check_release_version.py"], cwd=ROOT, check=True)
    print("Sports Big Board", VERSION, "materialized")


if __name__ == "__main__":
    main()
