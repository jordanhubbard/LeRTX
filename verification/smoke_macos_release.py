#!/usr/bin/env python3
"""Smoke-verify macOS LeRTX release deliverables on a Mac.

Usage: python3 verification/smoke_macos_release.py ARTIFACT [ARTIFACT ...]

Each ARTIFACT is a `LeRTX-<v>-macos-<arch>.dmg` or `.app.zip`. For each one:

* the disk image passes `hdiutil verify` and mounts read-only, or the zip
  extracts with `ditto` (the way Finder does);
* `LeRTX.app` has a lint-clean Info.plist with the release version, an
  executable launcher that parses, and exactly the expected Darwin lock;
* the bundled source answers the `defaults-basic` contract case;
* the real launcher runs end to end in a throwaway HOME: it stages the bundle
  into Application Support, runs `manage.py setup`, then execs
  `manage.py run`. Setup/run go through a Python shim that records the calls
  and answers `run` with the defaults command, so the multi-GB locked
  dependency install is not repeated here (`manage.py setup` is covered by
  test_desktop_manage.py).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "desktop/packaging"))
import build_release  # noqa: E402

SHIM = """#!/bin/bash
# Stand-in for python3.11/3.12 used by the LeRTX launcher smoke test.
echo "$*" >> "$LERTX_SMOKE_CALLS"
case "$1 $2" in
  "desktop/manage.py setup") exit 0 ;;
  "desktop/manage.py run") cd desktop/source && exec "$LERTX_SMOKE_PYTHON" main.py '[{"command":"defaults"}]' ;;
esac
exec "$LERTX_SMOKE_PYTHON" "$@"
"""


def expected_defaults(source):
    cases = json.loads((source / "tests/manifest.json").read_text())["cases"]
    return next(c["expected_result"] for c in cases if c["case_id"] == "defaults-basic")


def check_app(app, ver, lock):
    with (app / "Contents/Info.plist").open("rb") as handle:
        info = plistlib.load(handle)
    subprocess.run(["plutil", "-lint", "-s", str(app / "Contents/Info.plist")], check=True)
    assert info["CFBundleExecutable"] == "LeRTX" and info["CFBundleShortVersionString"] == ver, info
    launcher = app / "Contents/MacOS/LeRTX"
    assert os.access(launcher, os.X_OK), "launcher is not executable"
    subprocess.run(["bash", "-n", str(launcher)], check=True)
    resources = app / "Contents/Resources/app"
    assert (resources / "VERSION").read_text().strip() == ver
    locks = sorted(p.name for p in (resources / "desktop/locks").glob("*.txt"))
    assert locks == [f"{lock}.txt"], locks
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    out = subprocess.run([sys.executable, "-B", "main.py", '[{"command":"defaults"}]'],
                         cwd=resources / "desktop/source", check=True, capture_output=True,
                         text=True, timeout=60, env=env).stdout
    assert json.loads(out) == expected_defaults(resources / "desktop/source"), "defaults differ from contract"
    return launcher


def run_launcher(launcher, ver, work):
    home = work / "home"
    shims = work / "bin"
    shims.mkdir(parents=True)
    shim = shims / "python3.12"
    shim.write_text(SHIM)
    shim.chmod(0o755)
    (shims / "osascript").write_text("#!/bin/sh\nexit 0\n")  # never pop dialogs in CI
    (shims / "osascript").chmod(0o755)
    calls = work / "calls.txt"
    env = {"HOME": str(home), "PATH": f"{shims}:/usr/bin:/bin",
           "LERTX_SMOKE_CALLS": str(calls), "LERTX_SMOKE_PYTHON": sys.executable}
    result = subprocess.run([str(launcher)], env=env, timeout=120)
    log = (home / "Library/Logs/LeRTX/launcher.log").read_text()
    assert result.returncode == 0, log
    checkout = home / "Library/Application Support/LeRTX/checkout"
    assert (checkout / "VERSION").read_text().strip() == ver, log
    assert calls.read_text().splitlines() == ["desktop/manage.py setup", "desktop/manage.py run"], log
    defaults = json.loads(log.strip().splitlines()[-1])
    assert defaults == expected_defaults(checkout / "desktop/source"), log


def smoke(artifact):
    artifact = Path(artifact).resolve()
    ver = build_release.version()
    match = re.fullmatch(rf"LeRTX-{re.escape(ver)}-macos-(arm64|x86_64)\.(dmg|app\.zip)", artifact.name)
    assert match, f"unexpected artifact name {artifact.name}"
    lock = f"darwin-{match.group(1)}"
    with tempfile.TemporaryDirectory(prefix="lertx-macos-smoke-") as temporary:
        work = Path(temporary)
        if match.group(2) == "dmg":
            subprocess.run(["hdiutil", "verify", "-quiet", str(artifact)], check=True)
            mount = work / "mnt"
            mount.mkdir()
            subprocess.run(["hdiutil", "attach", "-quiet", "-readonly", "-nobrowse",
                            "-mountpoint", str(mount), str(artifact)], check=True)
            try:
                assert os.readlink(mount / "Applications") == "/Applications"
                # Drag-install: copy the app out of the image as Finder would.
                app = work / "Applications/LeRTX.app"
                app.parent.mkdir()
                subprocess.run(["ditto", str(mount / "LeRTX.app"), str(app)], check=True)
            finally:
                subprocess.run(["hdiutil", "detach", "-quiet", str(mount)], check=True)
        else:
            subprocess.run(["ditto", "-x", "-k", str(artifact), str(work / "unzipped")], check=True)
            app = work / "unzipped/LeRTX.app"
        launcher = check_app(app, ver, lock)
        run_launcher(launcher, ver, work)
    print(f"{artifact.name}: ok")


def main(paths):
    if sys.platform != "darwin" or not shutil.which("hdiutil"):
        raise SystemExit("macOS smoke verification must run on a Mac")
    if not paths:
        raise SystemExit(__doc__)
    for path in paths:
        smoke(path)


if __name__ == "__main__":
    main(sys.argv[1:])
