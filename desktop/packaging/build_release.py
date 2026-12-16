#!/usr/bin/env python3
"""Build LeRTX release deliverables for every supported platform from one host.

All outputs are derived from the curated, deterministic source bundle that
`desktop/manage.py package` already produces, so every platform ships the
same reviewed file set:

  LeRTX-<v>-portable.zip           any platform (manage.py / run.ps1 / make)
  lertx_<v>_amd64.deb              Linux x86-64 (Ubuntu/Debian)
  lertx_<v>_arm64.deb              Linux ARM64 (Ubuntu/Debian)
  LeRTX-<v>-linux-<arch>.tar.gz    Linux x86-64 / ARM64 relocatable archive
  LeRTX-<v>-macos.app.zip          macOS 11+ (arm64 and x86-64, Metal)
  LeRTX-<v>-macos-arm64.app.zip    macOS 11+ Apple silicon only (--platform darwin --arch arm64)
  LeRTX-<v>-macos-arm64.dmg        same app as a drag-to-Applications disk image (macOS hosts, hdiutil)
  LeRTX-Setup-<v>.exe              Windows 11 x86-64 per-user installer (NSIS)

The application itself is Python source; each installer stages it into a
writable per-user location and runs `manage.py setup`, which installs the
platform's hash-locked dependencies. Writes SHA256SUMS and vteam-release.json
next to the outputs.

Usage: python3 desktop/packaging/build_release.py [--out DIR] [--skip-windows]
       [--platform linux|darwin --arch amd64|arm64] [--channel NAME]
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[2]
PACKAGING = ROOT / "desktop" / "packaging"
EPOCH = 1767225600  # 2026-01-01T00:00:00Z, matching manage.py package entries.
LINUX_ARCHES = {"amd64": ("linux-x86_64", "x86_64"), "arm64": ("linux-arm64", "aarch64")}
DARWIN_ARCHES = {"amd64": ("darwin-x86_64", "x86_64"), "arm64": ("darwin-arm64", "arm64")}


def version():
    text = (ROOT / "desktop/source/lertx/branding.py").read_text(encoding="utf-8")
    match = re.search(r'^VERSION = "([^"]+)"$', text, re.M)
    if not match:
        raise RuntimeError("VERSION not found in desktop/source/lertx/branding.py")
    authority = json.loads((ROOT / "literate.project.json").read_text(encoding="utf-8"))["version"]
    if authority != match.group(1):
        raise RuntimeError(f"Version mirror drift: literate.project.json={authority} branding.py={match.group(1)}")
    return match.group(1)


def portable_zip():
    subprocess.run([sys.executable, str(ROOT / "desktop/manage.py"), "package"], check=True)
    return ROOT / "dist" / "LeRTX-prototype.zip"


def extract(bundle, destination):
    """Unpack the curated bundle (entries are LeRTX/<path>) into destination."""
    with zipfile.ZipFile(bundle) as archive:
        for info in archive.infolist():
            relative = Path(info.filename).relative_to("LeRTX")
            if ".." in relative.parts or relative.is_absolute():
                raise RuntimeError(f"Unsafe bundle entry {info.filename}")
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.read(info))
    return destination


def tree_files(base):
    return sorted((p for p in base.rglob("*") if p.is_file()), key=lambda p: p.relative_to(base).as_posix())


def tar_bytes(entries):
    """Deterministic gzip tarball. entries: (arcname, bytes|None, mode); None means directory."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.GNU_FORMAT) as archive:
        for name, data, mode in entries:
            info = tarfile.TarInfo(name)
            info.mtime, info.uid, info.gid, info.uname, info.gname = EPOCH, 0, 0, "root", "root"
            info.mode = mode
            if data is None:
                info.type = tarfile.DIRTYPE
                archive.addfile(info)
            else:
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
    out = io.BytesIO()
    with gzip.GzipFile(fileobj=out, mode="wb", mtime=EPOCH, compresslevel=9) as stream:
        stream.write(raw.getvalue())
    return out.getvalue()


def directories_for(paths):
    found = set()
    for path in paths:
        parent = Path(path).parent
        while str(parent) not in (".", "/", ""):
            found.add(parent.as_posix())
            parent = parent.parent
    return sorted(found)


def ar_archive(members):
    """Debian .deb container (ar). members: (name, bytes)."""
    out = bytearray(b"!<arch>\n")
    for name, data in members:
        header = f"{name:<16}{EPOCH:<12}{0:<6}{0:<6}{0o100644:<8o}{len(data):<10}`\n".encode()
        out += header + data
        if len(data) % 2:
            out += b"\n"
    return bytes(out)


def linux_payload(stage, ver, lock_name):
    """(path, bytes, mode) for files installed under /usr by the Linux packages."""
    entries = []
    for path in tree_files(stage):
        relative = path.relative_to(stage).as_posix()
        # Ship only this architecture's dependency lock; setup refuses others anyway.
        if relative.startswith("desktop/locks/") and relative != f"desktop/locks/{lock_name}.txt":
            continue
        entries.append((f"usr/lib/lertx/{relative}", path.read_bytes(), 0o644))
    entries.append(("usr/lib/lertx/VERSION", f"{ver}\n".encode(), 0o644))
    entries.append(("usr/bin/lertx", (PACKAGING / "linux/lertx").read_bytes(), 0o755))
    entries.append(("usr/share/applications/lertx.desktop", (PACKAGING / "linux/lertx.desktop").read_bytes(), 0o644))
    return entries


def build_deb(stage, ver, arch, out):
    lock_name, _ = LINUX_ARCHES[arch]
    files = linux_payload(stage, ver, lock_name)
    size_kb = sum(len(data) for _, data, _ in files) // 1024 + 1
    control = (
        f"Package: lertx\nVersion: {ver}\nArchitecture: {arch}\n"
        "Maintainer: LeRTX maintainers <noreply@lertx.invalid>\n"
        f"Installed-Size: {size_kb}\nSection: science\nPriority: optional\n"
        "Depends: python3 (>= 3.11) | python3.11 | python3.12, libegl1, libopengl0\n"
        "Recommends: python3-venv\n"
        "Homepage: https://github.com/jordanhubbard/LeRTX\n"
        "Description: LeRobot digital-twin desktop workspace (Omniverse RTX, USD, Newton)\n"
        " LeRTX pairs SO-101 robot arms with an RTX-rendered USD digital twin, live\n"
        " accuracy monitoring and sensor-feedback joint-limit discovery. Run `lertx`;\n"
        " first launch installs the hash-locked NVIDIA SDK wheels per user.\n"
    ).encode()
    md5sums = "".join(f"{hashlib.md5(data).hexdigest()}  {name}\n" for name, data, _ in files).encode()
    control_tar = tar_bytes([("./control", control, 0o644), ("./md5sums", md5sums, 0o644)])
    data_entries = [(f"./{d}", None, 0o755) for d in directories_for(name for name, _, _ in files)]
    data_entries += [(f"./{name}", data, mode) for name, data, mode in files]
    data_tar = tar_bytes(data_entries)
    target = out / f"lertx_{ver}_{arch}.deb"
    target.write_bytes(ar_archive([("debian-binary", b"2.0\n"), ("control.tar.gz", control_tar), ("data.tar.gz", data_tar)]))
    return target


def build_linux_tarball(stage, ver, arch, out):
    lock_name, machine = LINUX_ARCHES[arch]
    prefix = f"LeRTX-{ver}-linux-{machine}"
    entries = []
    for path in tree_files(stage):
        relative = path.relative_to(stage).as_posix()
        if relative.startswith("desktop/locks/") and relative != f"desktop/locks/{lock_name}.txt":
            continue
        entries.append((f"{prefix}/{relative}", path.read_bytes(), 0o644))
    entries.append((f"{prefix}/VERSION", f"{ver}\n".encode(), 0o644))
    entries.append((f"{prefix}/Makefile", (ROOT / "Makefile").read_bytes(), 0o644))
    dirs = [(f"{d}/", None, 0o755) for d in directories_for(name for name, _, _ in entries)]
    target = out / f"{prefix}.tar.gz"
    target.write_bytes(tar_bytes(dirs + entries))
    return target


def zip_entry(archive, name, data, mode):
    info = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
    info.create_system = 3
    info.external_attr = (0o100000 | mode) << 16
    info.compress_type = zipfile.ZIP_DEFLATED
    archive.writestr(info, data)


def build_macos_app_zip(stage, ver, out, arch=None):
    """Same LeRTX.app layout as macos/build.sh, assembled without macOS tools.

    With ``arch`` (a DARWIN_ARCHES key) the bundle carries only that
    architecture's lock and is named for it; otherwise it is universal.
    """
    lock_prefix = f"desktop/locks/{DARWIN_ARCHES[arch][0]}." if arch else "desktop/locks/darwin-"
    suffix = f"-{DARWIN_ARCHES[arch][1]}" if arch else ""
    target = out / f"LeRTX-{ver}-macos{suffix}.app.zip"
    plist = (PACKAGING / "macos/Info.plist.in").read_text(encoding="utf-8").replace("__VERSION__", ver)
    entries = [
        ("LeRTX.app/Contents/Info.plist", plist.encode(), 0o644),
        ("LeRTX.app/Contents/MacOS/LeRTX", (PACKAGING / "macos/launcher.sh").read_bytes(), 0o755),
        ("LeRTX.app/Contents/Resources/app/VERSION", f"{ver}\n".encode(), 0o644),
    ]
    for path in tree_files(stage):
        relative = path.relative_to(stage).as_posix()
        if relative.startswith("desktop/locks/") and not relative.startswith(lock_prefix):
            continue
        entries.append((f"LeRTX.app/Contents/Resources/app/{relative}", path.read_bytes(), 0o644))
    with zipfile.ZipFile(target, "w") as archive:
        for name, data, mode in sorted(entries):
            zip_entry(archive, name, data, mode)
    return target


def build_macos_dmg(app_zip, ver, arch, out, work):
    """Wrap an app zip in a compressed drag-to-Applications disk image (needs macOS hdiutil)."""
    hdiutil = shutil.which("hdiutil")
    if not hdiutil:
        raise RuntimeError("hdiutil (macOS) is required for the .dmg; build on a Mac or omit it")
    root = work / f"dmg-{arch}"
    root.mkdir()
    # ditto keeps the launcher's executable bit and the bundle layout intact.
    subprocess.run(["ditto", "-x", "-k", str(app_zip), str(root)], check=True)
    (root / "Applications").symlink_to("/Applications")
    target = out / f"LeRTX-{ver}-macos-{DARWIN_ARCHES[arch][1]}.dmg"
    subprocess.run([hdiutil, "create", "-quiet", "-volname", f"LeRTX {ver}", "-srcfolder", str(root),
                    "-fs", "HFS+", "-format", "UDZO", "-ov", str(target)], check=True)
    return target


def build_windows_installer(stage, ver, out, work):
    makensis = shutil.which("makensis")
    if not makensis:
        raise RuntimeError("makensis (NSIS 3) is required for the Windows installer; install `nsis` or pass --skip-windows")
    win = work / "windows"
    shutil.copytree(stage, win)
    for lock in (win / "desktop/locks").glob("*.txt"):
        if lock.name != "windows-x86_64.txt":
            lock.unlink()
    (win / "desktop/packaging/windows").mkdir(parents=True)
    shutil.copy2(PACKAGING / "windows/bootstrap.ps1", win / "desktop/packaging/windows/bootstrap.ps1")
    (win / "VERSION").write_text(f"{ver}\n", encoding="utf-8")
    target = out / f"LeRTX-Setup-{ver}.exe"
    subprocess.run([makensis, "-V2", "-INPUTCHARSET", "UTF8", f"-DAppVersion={ver}",
                    f"-DStageDir={win}", f"-DOutFile={target}", str(PACKAGING / "windows/LeRTX.nsi")], check=True)
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=ROOT / "dist" / "release")
    parser.add_argument("--skip-windows", action="store_true", help="omit the NSIS installer")
    parser.add_argument("--platform", choices=("all", "linux", "darwin", "windows"), default="all",
                        help="build only this platform's native deliverables (omits the portable zip)")
    parser.add_argument("--arch", choices=("all", *LINUX_ARCHES), default="all",
                        help="with --platform linux or darwin, build only this architecture")
    parser.add_argument("--no-dmg", action="store_true",
                        help="with --platform darwin --arch, skip the .dmg (it needs macOS hdiutil)")
    parser.add_argument("--channel", default="prerelease", help="channel recorded in vteam-release.json")
    args = parser.parse_args()
    if args.arch != "all" and args.platform not in ("linux", "darwin"):
        parser.error("--arch applies only to --platform linux or darwin")
    wants = lambda plat: args.platform in ("all", plat)
    ver = version()
    out = args.out.resolve()
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    artifacts = []
    with tempfile.TemporaryDirectory(prefix="lertx-release-") as temporary:
        work = Path(temporary)
        bundle = portable_zip()
        stage = extract(bundle, work / "stage")
        portable = out / f"LeRTX-{ver}-portable.zip"
        if args.platform == "all":
            shutil.copy2(bundle, portable)
            artifacts.append((portable, "any", "any", "package", "Portable source bundle; run `python desktop/manage.py run` (or run.ps1 on Windows)."))
        for arch in LINUX_ARCHES if wants("linux") else ():
            if args.arch not in ("all", arch):
                continue
            machine = LINUX_ARCHES[arch][1]
            artifacts.append((build_deb(stage, ver, arch, out), "linux", arch, "package",
                              f"Debian/Ubuntu package for Linux {machine}; install, then run `lertx`."))
            artifacts.append((build_linux_tarball(stage, ver, arch, out), "linux", arch, "package",
                              f"Relocatable Linux {machine} bundle; extract and run `make run`."))
        if wants("darwin") and args.arch != "all":
            machine = DARWIN_ARCHES[args.arch][1]
            app_zip = build_macos_app_zip(stage, ver, out, args.arch)
            artifacts.append((app_zip, "macos", args.arch, "binary",
                              f"LeRTX.app for macOS 11+ on {machine} (Metal renderer); unzip and open."))
            if not args.no_dmg:
                artifacts.append((build_macos_dmg(app_zip, ver, args.arch, out, work), "macos", args.arch,
                                  "installer", f"macOS {machine} disk image; drag LeRTX.app to Applications."))
        elif wants("darwin"):
            artifacts.append((build_macos_app_zip(stage, ver, out), "darwin", "arm64,x86_64", "binary",
                              "LeRTX.app for macOS 11+ (Apple silicon and Intel, Metal renderer)."))
        if wants("windows") and not args.skip_windows:
            artifacts.append((build_windows_installer(stage, ver, out, work), "windows", "amd64", "installer",
                              "Per-user Windows 11 x86-64 installer; requires an NVIDIA RTX GPU."))
    sums = "".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n" for p, *_ in artifacts)
    (out / "SHA256SUMS").write_text(sums, encoding="utf-8")
    single = {} if args.platform == "all" or args.arch == "all" else {
        "platform": "macos" if args.platform == "darwin" else args.platform, "arch": args.arch}
    (out / "vteam-release.json").write_text(json.dumps({
        "channel": args.channel, "version": ver, **single,
        "summary": (f"LeRTX {ver} release deliverables for Linux x86-64/ARM64, macOS arm64/x86-64 and Windows x86-64"
                    if args.platform == "all" else
                    f"LeRTX {ver} native release deliverables for {single.get('platform', args.platform)}/{args.arch}"),
        "artifacts": [{"file": p.name, "channel": args.channel, "platform": plat, "arch": arch,
                       "kind": kind, "summary": summary,
                       "sha256": hashlib.sha256(p.read_bytes()).hexdigest(), "bytes": p.stat().st_size}
                      for p, plat, arch, kind, summary in artifacts],
    }, indent=2) + "\n", encoding="utf-8")
    for path, *_ in artifacts:
        print(path)


if __name__ == "__main__":
    main()
