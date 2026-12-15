#!/usr/bin/env python3
"""Collect non-excluded system shared libraries into an AppDir/usr/lib directory.

Walks direct ELF DT_NEEDED dependencies (via ``readelf -d``) starting from the
Nuitka-bundled application binary, PySide6/Qt core shared libraries, and core
Qt platform/image/icon plugins. Libraries present on the official AppImage
excludelist or ABI-sensitive host desktop libraries (such as GLib, GTK3, DBus,
and systemd) are excluded so host drivers and desktop integrations remain clean.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from collections import deque
from pathlib import Path, PurePosixPath

# Official AppImage excludelist (https://github.com/AppImage/AppImages/blob/master/excludelist)
APPIMAGE_EXCLUDELIST: frozenset[str] = frozenset(
    {
        "ld-linux.so.2",
        "ld-linux-x86-64.so.2",
        "libanl.so.1",
        "libBrokenLocale.so.1",
        "libcidn.so.1",
        "libc.so.6",
        "libdl.so.2",
        "libm.so.6",
        "libmvec.so.1",
        "libnss_compat.so.2",
        "libnss_dns.so.2",
        "libnss_files.so.2",
        "libnss_hesiod.so.2",
        "libnss_nisplus.so.2",
        "libnss_nis.so.2",
        "libpthread.so.0",
        "libresolv.so.2",
        "librt.so.1",
        "libthread_db.so.1",
        "libutil.so.1",
        "libstdc++.so.6",
        "libGL.so.1",
        "libEGL.so.1",
        "libGLdispatch.so.0",
        "libGLX.so.0",
        "libOpenGL.so.0",
        "libdrm.so.2",
        "libglapi.so.0",
        "libgbm.so.1",
        "libxcb.so.1",
        "libX11.so.6",
        "libX11-xcb.so.1",
        "libwayland-client.so.0",
        "libasound.so.2",
        "libfontconfig.so.1",
        "libfreetype.so.6",
        "libharfbuzz.so.0",
        "libcom_err.so.2",
        "libexpat.so.1",
        "libgcc_s.so.1",
        "libgpg-error.so.0",
        "libICE.so.6",
        "libSM.so.6",
        "libusb-1.0.so.0",
        "libuuid.so.1",
        "libz.so.1",
        "libjack.so.0",
        "libpipewire-0.3.so.0",
        "libxcb-dri3.so.0",
        "libxcb-dri2.so.0",
        "libfribidi.so.0",
        "libgmp.so.10",
    }
)

# ABI-sensitive desktop/OS libraries that must come from the host to avoid
# symbol conflicts with host GTK themes, GIO modules, DBus, and NSS.
HOST_DESKTOP_EXCLUDELIST: frozenset[str] = frozenset(
    {
        "libglib-2.0.so.0",
        "libgobject-2.0.so.0",
        "libgio-2.0.so.0",
        "libgmodule-2.0.so.0",
        "libgthread-2.0.so.0",
        "libdbus-1.so.3",
        "libsystemd.so.0",
        "libudev.so.1",
        "libnss3.so",
        "libnssutil3.so",
        "libsmime3.so",
        "libnspr4.so",
        "libkrb5.so.3",
        "libk5crypto.so.3",
        "libkrb5support.so.0",
        "libgssapi_krb5.so.2",
        "libkeyutils.so.1",
        "libselinux.so.1",
        "libp11-kit.so.0",
        "libpcre2-8.so.0",
        "libpcre.so.3",
        "libgtk-3.so.0",
        "libgdk-3.so.0",
        "libpango-1.0.so.0",
        "libpangocairo-1.0.so.0",
        "libpangoft2-1.0.so.0",
        "libcairo.so.2",
        "libcairo-gobject.so.2",
        "libgdk_pixbuf-2.0.so.0",
        "libthai.so.0",
        "libdatrie.so.1",
        "libatk-1.0.so.0",
        "libcups.so.2",
        "libpulse.so.0",
    }
)

_SKIP_PLUGIN_SUBDIRS: frozenset[str] = frozenset(
    {
        "platformthemes",
        "sqldrivers",
        "multimedia",
    }
)

_SKIP_PLUGIN_FILES: frozenset[str] = frozenset(
    {
        "libqpdf.so",
        "libqvnc.so",
        "libqtvirtualkeyboardplugin.so",
    }
)

_NEEDED_RE = re.compile(r"\(NEEDED\)\s+Shared library:\s+\[([^\]]+)\]")


def parse_excludelist(path: Path) -> set[str]:
    """Parse an AppImage excludelist file into a set of library filenames."""
    entries: set[str] = set()
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if line:
            entries.add(line)
    return entries


def parse_readelf_needed(output: str) -> list[str]:
    """Extract direct DT_NEEDED library names from ``readelf -d`` output."""
    return _NEEDED_RE.findall(output)


def parse_ldd_mapping(output: str) -> dict[str, str]:
    """Parse ``ldd`` stdout lines into ``{soname: resolved_abs_path}``."""
    mapping: dict[str, str] = {}
    for line in output.splitlines():
        if "=>" not in line:
            continue
        left, right = line.split("=>", 1)
        soname = left.strip()
        target = right.strip().split(" ", 1)[0].strip()
        if (
            soname
            and target
            and target != "not"
            and PurePosixPath(target).is_absolute()
        ):
            mapping[soname] = target
    return mapping


def _is_elf_file(path: Path) -> bool:
    """Return True if *path* starts with the ELF magic header."""
    try:
        with path.open("rb") as fh:
            return fh.read(4) == b"\x7fELF"
    except OSError:
        return False


def _discover_seed_elfs(bin_dir: Path) -> list[Path]:
    """Collect seed ELF binaries and core Qt plugins inside *bin_dir*."""
    seeds: list[Path] = []
    plugins_root = bin_dir / "PySide6" / "qt-plugins"

    for path in sorted(bin_dir.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        if plugins_root in path.parents:
            rel_parts = path.relative_to(plugins_root).parts
            if rel_parts and rel_parts[0] in _SKIP_PLUGIN_SUBDIRS:
                continue
            if path.name in _SKIP_PLUGIN_FILES:
                continue
        if (
            path.name == "Immich-Go-GUI"
            or ".so" in path.name
            or os.access(path, os.X_OK)
        ) and _is_elf_file(path):
            seeds.append(path)

    return seeds


def _get_direct_needed(elf_path: Path) -> list[str]:
    res = subprocess.run(
        ["readelf", "-d", str(elf_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        return []
    return parse_readelf_needed(res.stdout)


def _get_ldd_map(elf_path: Path, search_dirs: list[Path]) -> dict[str, str]:
    env = os.environ.copy()
    ld_parts = [str(d) for d in search_dirs if d.is_dir()]
    if env.get("LD_LIBRARY_PATH"):
        ld_parts.append(env["LD_LIBRARY_PATH"])
    env["LD_LIBRARY_PATH"] = ":".join(ld_parts)
    res = subprocess.run(
        ["ldd", str(elf_path)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    if res.returncode != 0:
        return {}
    return parse_ldd_mapping(res.stdout)


def collect_appimage_libs(
    bin_dir: Path,
    lib_dir: Path,
    extra_excludelist: Path | None = None,
) -> list[str]:
    """Copy required non-excluded shared libraries from the host into *lib_dir*.

    Returns the sorted list of copied library filenames.
    """
    lib_dir.mkdir(parents=True, exist_ok=True)

    excluded = set(APPIMAGE_EXCLUDELIST) | set(HOST_DESKTOP_EXCLUDELIST)
    if extra_excludelist is not None and extra_excludelist.is_file():
        excluded |= parse_excludelist(extra_excludelist)

    bundled_names: set[str] = {
        p.name for p in bin_dir.rglob("*") if p.is_file() or p.is_symlink()
    }
    search_dirs = [lib_dir, bin_dir, bin_dir / "PySide6"]

    queue: deque[Path] = deque(_discover_seed_elfs(bin_dir))
    scanned: set[Path] = set()
    copied: set[str] = set()

    while queue:
        elf = queue.popleft()
        if elf in scanned:
            continue
        scanned.add(elf)

        needed = _get_direct_needed(elf)
        if not needed:
            continue

        ldd_map: dict[str, str] | None = None
        for soname in needed:
            if soname in excluded or soname in bundled_names or soname in copied:
                continue
            dest = lib_dir / soname
            if dest.exists():
                copied.add(soname)
                queue.append(dest)
                continue

            if ldd_map is None:
                ldd_map = _get_ldd_map(elf, search_dirs)
            host_path_str = ldd_map.get(soname)
            if not host_path_str:
                continue

            host_path = Path(host_path_str).resolve()
            if not host_path.is_file():
                continue

            # Never copy something whose resolved filename is already bundled under bin_dir
            try:
                host_path.relative_to(bin_dir.resolve())
                continue
            except ValueError:
                pass

            shutil.copy2(host_path, dest)
            copied.add(soname)
            queue.append(dest)

    return sorted(copied)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Bundle non-excluded system shared libraries into AppDir/usr/lib."
    )
    parser.add_argument(
        "--bin-dir",
        type=Path,
        required=True,
        help="Path to AppDir/usr/bin containing Nuitka app.dist contents.",
    )
    parser.add_argument(
        "--lib-dir",
        type=Path,
        required=True,
        help="Destination AppDir/usr/lib directory for collected libraries.",
    )
    parser.add_argument(
        "--excludelist",
        type=Path,
        default=None,
        help="Optional path to an AppImage excludelist file to merge.",
    )
    args = parser.parse_args(argv)

    if not args.bin_dir.is_dir():
        print(f"Error: bin-dir does not exist: {args.bin_dir}", file=sys.stderr)
        return 1

    copied = collect_appimage_libs(
        bin_dir=args.bin_dir,
        lib_dir=args.lib_dir,
        extra_excludelist=args.excludelist,
    )
    print(f"Collected {len(copied)} shared libraries into {args.lib_dir}:")
    for name in copied:
        print(f"  - {name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
