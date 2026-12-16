#!/usr/bin/env python3
"""Verify per-platform release deliverables built by desktop/packaging/build_release.py.

Builds every artifact into a temporary directory and checks, without any
third-party packages, that each one carries the curated source bundle, only
its own platform lock, an executable launcher and a consistent version, and
that the Linux and macOS formats are byte-reproducible.

Usage: python3 -B verification/test_release_packages.py
"""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("build_release", ROOT / "desktop/packaging/build_release.py")
build_release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build_release)


def ar_members(path):
    data = path.read_bytes()
    assert data.startswith(b"!<arch>\n"), "deb is not an ar archive"
    offset, members = 8, {}
    while offset < len(data):
        header = data[offset:offset + 60]
        name, size = header[:16].decode().strip(), int(header[48:58].decode())
        members[name] = data[offset + 60:offset + 60 + size]
        offset += 60 + size + (size % 2)
    return members


def check_deb(path, ver, arch, lock):
    members = ar_members(path)
    assert list(members) == ["debian-binary", "control.tar.gz", "data.tar.gz"], list(members)
    assert members["debian-binary"] == b"2.0\n"
    with tarfile.open(fileobj=io.BytesIO(members["control.tar.gz"])) as control:
        text = control.extractfile("./control").read().decode()
    assert f"Version: {ver}\n" in text and f"Architecture: {arch}\n" in text, text
    with tarfile.open(fileobj=io.BytesIO(members["data.tar.gz"])) as data:
        entries = {m.name: m for m in data.getmembers()}
        launcher = entries["./usr/bin/lertx"]
        assert launcher.mode == 0o755 and launcher.uid == 0, oct(launcher.mode)
        assert data.extractfile("./usr/lib/lertx/VERSION").read().decode().strip() == ver
        assert "./usr/lib/lertx/desktop/manage.py" in entries
        assert "./usr/share/applications/lertx.desktop" in entries
        locks = sorted(n for n in entries if n.startswith("./usr/lib/lertx/desktop/locks/") and n.endswith(".txt"))
        assert locks == [f"./usr/lib/lertx/desktop/locks/{lock}.txt"], locks
    if shutil.which("dpkg-deb"):
        info = subprocess.run(["dpkg-deb", "--field", str(path), "Package", "Version", "Architecture"],
                              check=True, capture_output=True, text=True).stdout
        assert info.split() == ["Package:", "lertx", "Version:", ver, "Architecture:", arch], info


def main():
    ver = build_release.version()
    with tempfile.TemporaryDirectory(prefix="lertx-release-test-") as temporary:
        out = Path(temporary) / "out"
        command = [sys.executable, "-B", str(ROOT / "desktop/packaging/build_release.py"), "--out", str(out)]
        if not shutil.which("makensis"):
            command.append("--skip-windows")
            print("makensis not found; Windows installer not checked")
        subprocess.run(command, check=True, stdout=subprocess.DEVNULL)
        release = json.loads((out / "vteam-release.json").read_text(encoding="utf-8"))
        assert release["version"] == ver
        sums = dict(reversed(line.split("  ")) for line in (out / "SHA256SUMS").read_text().splitlines())
        for artifact in release["artifacts"]:
            path = out / artifact["file"]
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            assert digest == artifact["sha256"] == sums[path.name], path.name
        assert all(a["kind"] in {"installer", "binary", "package"} for a in release["artifacts"]), release
        platforms = {(a["platform"], a["arch"]) for a in release["artifacts"]}
        assert {("linux", "amd64"), ("linux", "arm64"), ("darwin", "arm64,x86_64"), ("any", "any")} <= platforms

        portable = zipfile.ZipFile(out / f"LeRTX-{ver}-portable.zip")
        bundle_names = {n.removeprefix("LeRTX/") for n in portable.namelist()}
        assert "desktop/manage.py" in bundle_names and "run.ps1" in bundle_names

        check_deb(out / f"lertx_{ver}_amd64.deb", ver, "amd64", "linux-x86_64")
        check_deb(out / f"lertx_{ver}_arm64.deb", ver, "arm64", "linux-arm64")

        for machine, lock in (("x86_64", "linux-x86_64"), ("aarch64", "linux-arm64")):
            with tarfile.open(out / f"LeRTX-{ver}-linux-{machine}.tar.gz") as archive:
                names = set(archive.getnames())
            prefix = f"LeRTX-{ver}-linux-{machine}/"
            assert {prefix + "Makefile", prefix + "desktop/manage.py", prefix + f"desktop/locks/{lock}.txt"} <= names
            assert not any("/locks/" in n and lock not in n and n.endswith(".txt") for n in names)

        with zipfile.ZipFile(out / f"LeRTX-{ver}-macos.app.zip") as app:
            launcher = app.getinfo("LeRTX.app/Contents/MacOS/LeRTX")
            assert (launcher.external_attr >> 16) & 0o777 == 0o755
            assert f"<string>{ver}</string>" in app.read("LeRTX.app/Contents/Info.plist").decode()
            locks = sorted(n for n in app.namelist() if "/desktop/locks/" in n)
            assert [Path(n).name for n in locks] == ["darwin-arm64.txt", "darwin-x86_64.txt"], locks
            app_names = {n.removeprefix("LeRTX.app/Contents/Resources/app/") for n in app.namelist()}
            missing = {n for n in bundle_names if not n.startswith("desktop/locks/")} - app_names
            assert not missing, sorted(missing)[:5]

        windows = out / f"LeRTX-Setup-{ver}.exe"
        if windows.exists():
            head = windows.read_bytes()[:2]
            assert head == b"MZ", "Windows installer is not a PE executable"

        # Reproducibility: rebuilding Linux and macOS formats from the same stage is byte-identical.
        stage = build_release.extract(out / f"LeRTX-{ver}-portable.zip", Path(temporary) / "stage")
        again = Path(temporary) / "again"
        again.mkdir()
        rebuilt = [build_release.build_deb(stage, ver, "amd64", again),
                   build_release.build_linux_tarball(stage, ver, "arm64", again),
                   build_release.build_macos_app_zip(stage, ver, again)]
        for path in rebuilt:
            assert path.read_bytes() == (out / path.name).read_bytes(), f"{path.name} is not reproducible"

        # A single-platform build (one CI runner per platform) ships only that platform's natives.
        single = Path(temporary) / "linux-amd64"
        subprocess.run([sys.executable, "-B", str(ROOT / "desktop/packaging/build_release.py"), "--out", str(single),
                        "--platform", "linux", "--arch", "amd64", "--channel", "developers"],
                       check=True, stdout=subprocess.DEVNULL)
        only = json.loads((single / "vteam-release.json").read_text(encoding="utf-8"))
        assert only["channel"] == "developers"
        assert sorted(a["file"] for a in only["artifacts"]) == sorted(
            [f"LeRTX-{ver}-linux-x86_64.tar.gz", f"lertx_{ver}_amd64.deb"]), only
        assert all((a["channel"], a["platform"], a["arch"], a["kind"]) == ("developers", "linux", "amd64", "package")
                   for a in only["artifacts"]), only
        assert sorted(p.name for p in single.iterdir()) == sorted(
            [a["file"] for a in only["artifacts"]] + ["SHA256SUMS", "vteam-release.json"])
        for artifact in only["artifacts"]:
            assert (single / artifact["file"]).read_bytes() == (out / artifact["file"]).read_bytes(), artifact["file"]

        # A single-architecture macOS build ships an arm64-only app (and, on a Mac, a .dmg).
        mac = Path(temporary) / "macos-arm64"
        on_mac = sys.platform == "darwin" and shutil.which("hdiutil")
        subprocess.run([sys.executable, "-B", str(ROOT / "desktop/packaging/build_release.py"), "--out", str(mac),
                        "--platform", "darwin", "--arch", "arm64", "--channel", "developers",
                        *(() if on_mac else ("--no-dmg",))], check=True, stdout=subprocess.DEVNULL)
        mac_release = json.loads((mac / "vteam-release.json").read_text(encoding="utf-8"))
        assert (mac_release["platform"], mac_release["arch"]) == ("macos", "arm64"), mac_release
        expected = {f"LeRTX-{ver}-macos-arm64.app.zip": "binary"}
        if on_mac:
            expected[f"LeRTX-{ver}-macos-arm64.dmg"] = "installer"
        assert {a["file"]: a["kind"] for a in mac_release["artifacts"]} == expected, mac_release
        assert all((a["channel"], a["platform"], a["arch"]) == ("developers", "macos", "arm64")
                   for a in mac_release["artifacts"]), mac_release
        with zipfile.ZipFile(mac / f"LeRTX-{ver}-macos-arm64.app.zip") as app:
            locks = [Path(n).name for n in app.namelist() if "/desktop/locks/" in n]
            assert locks == ["darwin-arm64.txt"], locks
        if on_mac:
            subprocess.run([sys.executable, "-B", str(ROOT / "verification/smoke_macos_release.py"),
                            *(str(mac / name) for name in expected)], check=True)
        else:
            print("not on macOS; .dmg build and launcher smoke not checked")
    print(f"release packages for LeRTX {ver}: ok ({len(release['artifacts'])} artifacts)")


if __name__ == "__main__":
    main()
