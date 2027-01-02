"""Exercise the actual .cmd and Windows PowerShell compiler in a disposable directory.

Only the remote read and the browser entry point are replaced by fixtures. This
test never opens the browser or touches an installed copy or profile.
"""
from pathlib import Path
import base64
import hashlib
import json
import os
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]
REMOTE = "desktop/windows/Start Sports Big Board.cmd"
source = (ROOT / REMOTE).read_text(encoding="ascii")
release = re.search(r'public const string Release = "(\d+\.\d+\.\d+)";', source)[1]
newer = str(int(release.split(".")[0]) + 1) + ".0.0"
assert source.count("\n::WindowHelper\n") == 1
assert source.count("https://api.github.com/") == 1
assert "/contents/" + REMOTE.replace(" ", "%20") + "?ref=main" in source
assert 'set "SBB_BROWSER=%%~D' in source
assert "AllowAutoRedirect = false" in source and "response.Wait(4000)" in source
assert "File.Replace(stage, path, backup)" in source
assert source.index("var start = Compile(") < source.index("File.Replace(stage")
assert "side == \"free\"" in source and "DwmGetWindowAttribute" in source


def crlf(text):
    return text.replace("\n", "\r\n").encode("ascii")


def response(content):
    digest = hashlib.sha1(b"blob %d\x00" % len(content) + content).hexdigest()
    return dict(type="file", path=REMOTE, encoding="base64", size=len(content),
                content=base64.b64encode(content).decode(), sha=digest)


def exercise(folder):
    launcher = folder / "Start Sports Big Board.cmd"
    backup = Path(str(launcher) + ".bak")
    result = folder / "opened.txt"
    feed = folder / "github.json"
    # Keep the exact bootstrap and compiler. Mock the network and process launch
    # inside both test versions so the invocation records which one ran.
    test = source[:source.index("        ServicePointManager.SecurityProtocol")]
    test += '''        string file = Environment.GetEnvironmentVariable("TEST_FEED");
        if (!File.Exists(file)) throw new TimeoutException("GitHub timeout");
        return File.ReadAllText(file);
    }

'''
    test += source[source.index("    static string BlobId"):]
    test = test[:test.index("        // Per-monitor V2")] + '''        File.AppendAllText(Environment.GetEnvironmentVariable("TEST_RESULT"),
            Release + "|" + side + "|" + browser + "|" + profile + "|" + url + Environment.NewLine);
    }
}
// End Sports Big Board launcher
'''
    original = crlf(test)
    upgrade = crlf(test.replace('Release = "' + release + '"', 'Release = "' + newer + '"')
                   .replace('\n// End Sports', '\n// Changed length for batch reader test\n// End Sports'))
    assert original != upgrade
    env = dict(os.environ, TEST_FEED=str(feed), TEST_RESULT=str(result))
    fake = folder / "fake"
    # cmd.exe may restore system program directories at process creation.
    # Set the fake search roots inside the test shell before calling the launcher.
    wrapper = folder / "launch-test.cmd"
    wrapper.write_bytes(crlf('''@echo off
setlocal DisableDelayedExpansion
set "ProgramFiles=%~dp0fake"
set "ProgramFiles(x86)=%~dp0fake"
set "LOCALAPPDATA=%~dp0fake"
call "Start Sports Big Board.cmd" %1
exit /b %errorlevel%
'''))
    edge = fake / "Microsoft/Edge/Application/msedge.exe"
    chrome = fake / "Google/Chrome/Application/chrome.exe"
    for target in (edge, chrome):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch()

    def check(label, doc, expected=release, side="right", local=original):
        launcher.write_bytes(local)
        result.unlink(missing_ok=True)
        backup.unlink(missing_ok=True)
        feed.unlink(missing_ok=True)
        if doc is not None:
            feed.write_text(json.dumps(doc), encoding="ascii")
        run = subprocess.run(["cmd.exe", "/d", "/c", wrapper.name, side],
                             cwd=folder, env=env, capture_output=True, timeout=25)
        output = (run.stdout + run.stderr).decode("ascii", "replace")
        print(label, output.strip(), flush=True)
        assert run.returncode == 0 and result.exists(), output
        opened = result.read_text(encoding="utf-8").splitlines()
        assert len(opened) == 1, opened
        actual, mode, exe, profile, url = opened[0].split("|")
        assert actual == expected and mode == side, opened
        target = edge if edge.exists() else chrome
        assert Path(exe) == target and Path(profile) == fake / "PocketReplay" / target.stem, opened
        assert url.endswith("/sports-big-board/ui/pocketreplay/")
        assert launcher.read_bytes() == (upgrade if expected == newer and local == original else local)
        if local == original and expected == newer:
            assert backup.read_bytes() == original
        else:
            assert not backup.exists()
        assert not list(folder.glob("*.tmp")) and not list(folder.glob("*.update-lock"))

    check("no change", response(original))
    check("update immediately", response(upgrade), newer, "left")
    check("no downgrade", response(original), newer, "free", upgrade)
    check("unavailable", None)
    check("wrong path", dict(response(upgrade), path="other.cmd"))
    check("size mismatch", dict(response(upgrade), size=1))
    check("invalid digest", dict(response(upgrade), sha="0"*40))
    check("unexpected content", response(b"<html>unavailable</html>"))
    check("incomplete", response(upgrade[:-48]))
    check("compile failure", response(upgrade.replace(b"public static void Open", b"bad syntax")))
    launcher.write_bytes(original)
    launcher.chmod(0o444)
    try:
        feed.write_text(json.dumps(response(upgrade)), encoding="ascii")
        result.unlink(missing_ok=True)
        subprocess.run(["cmd.exe", "/d", "/c", wrapper.name, "auto"],
                       cwd=folder, env=env, check=True, timeout=25)
        assert launcher.read_bytes() == original
        assert result.read_text().startswith(release + "|auto|")
        assert not list(folder.glob("*.tmp"))
    finally:
        launcher.chmod(0o666)
    edge.unlink()
    check("Chrome fallback", response(original), side="free")
    print("PASS Windows launcher replacement, preservation and single launch")


if __name__ == "__main__":
    print("PASS launcher structure and version", release)
    if os.name == "nt":
        with tempfile.TemporaryDirectory(prefix="Board & test! ") as work:
            exercise(Path(work))
    else:
        print("SKIP cmd.exe and Windows PowerShell runtime tests on this platform")
