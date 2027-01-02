"""Bundle the Desktop updater into the standalone Windows launcher."""
import argparse
from pathlib import Path

windows = Path(__file__).resolve().parent
launcher = windows.parents[1] / "Start-PocketReplay.cmd"
marker = "// Bundled Desktop updater. Regenerate with desktop/windows/sync_launcher.py.\n"
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--check", action="store_true")
args = parser.parse_args()
existing = launcher.read_text(encoding="ascii")
if existing.count(marker) != 1:
    raise SystemExit("Missing launcher source marker")
source = (windows / "PocketReplay.Desktop/Updates.cs").read_text(encoding="utf-8")
# The built-in Windows PowerShell compiler supports C# 5. Place file-level
# imports inside the second namespace so the launcher can remain one file.
imports, body = source.split("namespace PocketReplay.Desktop\n{\n", 1)
source = "namespace PocketReplay.Desktop\n{\n" + "".join(
    "    " + line if line.strip() else line for line in imports.splitlines(keepends=True)
) + body
source = source.replace("release?.draft", "release == null || release.draft").replace("…", "...")
expected = existing.split(marker)[0] + marker + source
if args.check:
    if existing != expected:
        raise SystemExit("Run python desktop/windows/sync_launcher.py to update Start-PocketReplay.cmd")
    print("PASS standalone launcher matches the Desktop updater")
else:
    launcher.write_bytes(expected.replace("\n", "\r\n").encode("ascii"))
