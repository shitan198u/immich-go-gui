"""AppImage detection for in-place self-update.

Qt-free. The Type 2 AppImage runtime exports ``APPIMAGE`` (absolute path
to the AppImage file, symlinks resolved) and ``APPDIR`` (SquashFS
mountpoint) before ``AppRun`` runs, so ``$APPIMAGE`` is the authoritative
signal for "the running process is an AppImage" and the only trustworthy
host-side path for the file an update would replace.

Negative probes exist to guarantee a *correct* ``None`` rather than a wrong
positive: a FUSE-mounted run whose ``$APPIMAGE`` was scrubbed, and a run
from ``--appimage-extract`` output, both have no single host-side
``.AppImage`` file to replace, so they must never be reported as
update-capable. See docs/user-guide/platform-notes.md.
"""

from __future__ import annotations

import logging
import os
import re
import struct
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

_log = logging.getLogger(__name__)

# FUSE mountpoints created by the AppImage runtime look like
# ``/tmp/.mount_ImmichXXXXxx/``; match any path segment starting ``.mount_``.
APPIMAGE_MOUNT_RE = re.compile(r"(?:^|/)\.mount_[^/]+(?:/|$)")


@dataclass(frozen=True)
class AppImageInfo:
    """Where the running AppImage lives on the host filesystem."""

    path: Path  # resolved absolute path to the .AppImage file
    appdir: Path | None  # $APPDIR mountpoint, when set and a directory
    method: str  # detection method; currently always "env"


_ELF_MAGIC = b"\x7fELF"
_SHN_UNDEF = 0
_SHN_XINDEX = 0xFFFF
_SHT_PROGBITS = 1
_SHT_STRTAB = 3


@dataclass(frozen=True)
class _SectionHeader:
    name_off: int
    sh_type: int
    offset: int
    size: int


def _is_mounted_path(path: str) -> bool:
    return bool(APPIMAGE_MOUNT_RE.search(path))


def _is_extracted_path(path: str) -> bool:
    return "squashfs-root" in Path(path).parts


def get_appimage_info(
    environ: Mapping[str, str] | None = None,
    *,
    exe_path: str | None = None,
    proc_exe: str | None = None,
) -> AppImageInfo | None:
    """Return AppImageInfo when running from a mounted AppImage, else None.

    Detection order (first hit wins):

    1. ``$APPIMAGE`` set, non-empty, and pointing at an existing file.
       The ``is_file()`` guard rejects stale/typo'd exported values that
       would otherwise misdirect an update at the wrong file.
    2. Negative probe: ``/proc/self/exe`` (or the injected ``proc_exe``)
       under a ``/.mount_*`` FUSE mountpoint. The host path is not
       recoverable from a mount, so this returns ``None`` (debug log only).
    3. Negative probe: ``exe_path`` (default ``sys.executable``) under a
       ``squashfs-root`` tree. Extracted runs have no ``.AppImage`` file
       to replace, so this returns ``None``.

    No probe hits -> ``None``. Never raises.
    """
    try:
        env = os.environ if environ is None else environ
        raw = (env.get("APPIMAGE") or "").strip()
        if raw:
            candidate = Path(raw)
            if candidate.is_file():
                appdir_raw = (env.get("APPDIR") or "").strip()
                appdir: Path | None = None
                if appdir_raw and Path(appdir_raw).is_dir():
                    appdir = Path(appdir_raw)
                return AppImageInfo(
                    path=candidate.resolve(),
                    appdir=appdir,
                    method="env",
                )
            _log.debug("APPIMAGE=%r ignored: not an existing file", raw)

        if proc_exe is None and os.path.exists("/proc/self/exe"):
            proc_exe = os.readlink("/proc/self/exe")
        if proc_exe and _is_mounted_path(proc_exe):
            _log.debug(
                "Running from FUSE mount %r; host AppImage path not recoverable",
                proc_exe,
            )
            return None

        exe = exe_path or sys.executable
        if exe and _is_extracted_path(exe):
            _log.debug("Running from extracted AppImage tree %r", exe)
            return None
        return None
    except Exception as exc:  # detection must never break startup
        _log.debug("AppImage detection failed: %s", exc)
        return None


def is_appimage(
    environ: Mapping[str, str] | None = None,
    *,
    exe_path: str | None = None,
    proc_exe: str | None = None,
) -> bool:
    """Return True when the process is running inside an AppImage."""
    return get_appimage_info(environ, exe_path=exe_path, proc_exe=proc_exe) is not None


_APPIMAGE_LD_MARKERS = frozenset(
    {
        "IMMICH_GO_GUI_UNSET_LD_LIBRARY_PATH",
        "IMMICH_GO_GUI_ORIG_LD_LIBRARY_PATH",
    }
)


def restore_appimage_ld_library_path(
    env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Return a copy of *env* with bundled AppImage ``LD_LIBRARY_PATH`` undone."""
    cleaned = dict(os.environ if env is None else env)
    unset_ld = cleaned.pop("IMMICH_GO_GUI_UNSET_LD_LIBRARY_PATH", None)
    orig_ld = cleaned.pop("IMMICH_GO_GUI_ORIG_LD_LIBRARY_PATH", None)
    if unset_ld:
        cleaned.pop("LD_LIBRARY_PATH", None)
    elif orig_ld is not None:
        cleaned["LD_LIBRARY_PATH"] = orig_ld
    return cleaned


def appimage_update_capable(
    environ: Mapping[str, str] | None = None,
    *,
    exe_path: str | None = None,
    proc_exe: str | None = None,
) -> bool:
    """True when in-place update is possible: AppImage + writable target.

    Requires both the directory (where ``os.replace`` writes) and the file
    itself to be writable; a read-only location (e.g. a distro package
    of an AppImage) gets the browser handoff instead of a doomed replace.
    """
    info = get_appimage_info(environ, exe_path=exe_path, proc_exe=proc_exe)
    if info is None:
        return False
    try:
        parent_mode = os.W_OK | (os.X_OK if os.name == "posix" else 0)
        return os.access(info.path.parent, parent_mode) and os.access(
            info.path, os.W_OK
        )
    except OSError:
        return False


def _elf_section_headers(f) -> list[_SectionHeader]:
    """Parse ELF64/32 section headers; return [] when not an ELF file."""
    f.seek(0)
    ident = f.read(16)
    if len(ident) < 16 or ident[:4] != _ELF_MAGIC or ident[5] != 1:
        return []
    ei_class = ident[4]  # 1 = ELFCLASS32, 2 = ELFCLASS64
    if ei_class == 2:
        f.seek(0x28)
        raw = f.read(24)
        if len(raw) < 24:
            return []
        shoff = struct.unpack("<Q", raw[:8])[0]
        # raw[8:12]=flags, [12:14]=ehsize, [14:16]=phentsize, [16:18]=phnum,
        # [18:20]=shentsize, [20:22]=shnum, [22:24]=shstrndx
        shentsize, shnum, shstrndx = struct.unpack("<HHH", raw[18:24])
        if shentsize != 64:
            return []
        fmt = "<IIQQQQIIQQ"
        size_off, link_off = 32, 40
    elif ei_class == 1:
        f.seek(0x20)
        raw = f.read(20)
        if len(raw) < 20:
            return []
        shoff = struct.unpack("<I", raw[:4])[0]
        # raw[0:4]=shoff, [4:8]=flags, [8:10]=ehsize, [10:12]=phentsize,
        # [12:14]=phnum, [14:16]=shentsize, [16:18]=shnum, [18:20]=shstrndx
        shentsize, shnum, shstrndx = struct.unpack("<HHH", raw[14:20])
        if shentsize != 40:
            return []
        fmt = "<IIIIIIIIII"
        size_off, link_off = 20, 24
    else:
        return []
    if shoff == 0 or shentsize == 0:
        return []
    if shnum == _SHN_UNDEF:
        # Real count is stored in sh_size of section header 0.
        f.seek(shoff)
        first = f.read(shentsize)
        if len(first) < shentsize:
            return []
        shnum = struct.unpack(
            "<Q" if ei_class == 2 else "<I",
            first[size_off : size_off + (8 if ei_class == 2 else 4)],
        )[0]
    if shstrndx == _SHN_XINDEX:
        f.seek(shoff)
        first = f.read(shentsize)
        if len(first) < shentsize:
            return []
        shstrndx = struct.unpack("<I", first[link_off : link_off + 4])[0]
    headers: list[_SectionHeader] = []
    for index in range(shnum):
        f.seek(shoff + index * shentsize)
        raw = f.read(shentsize)
        if len(raw) < shentsize:
            return []
        values = struct.unpack(fmt, raw)
        headers.append(
            _SectionHeader(
                name_off=values[0],
                sh_type=values[1],
                offset=values[4],
                size=values[5],
            )
        )
    return headers


def _find_upd_info_section(f, headers: list[_SectionHeader]) -> _SectionHeader | None:
    """Locate the ``.upd_info`` section via the section-name string table."""
    if not headers or headers[0].sh_type != 0:
        return None
    # Section 0 is the null section; the name table index is the last
    # header whose name is ".shstrtab" — recover it from the header that
    # follows the ELF header convention used by appimagetool: it is the
    # final header. Fall back to scanning for a STRTAB named .shstrtab.
    strtab = None
    for header in headers:
        if header.sh_type == _SHT_STRTAB:
            f.seek(header.offset)
            candidate = f.read(header.size)
            if b".shstrtab\x00" in candidate:
                strtab = candidate
                break
    if strtab is None:
        return None
    for header in headers:
        if header.sh_type != _SHT_PROGBITS:
            continue
        end = strtab.find(b"\x00", header.name_off)
        if end == -1:
            continue
        if strtab[header.name_off : end] == b".upd_info":
            return header
    return None


def read_appimage_update_info(path: Path) -> str | None:
    """Return the embedded ``zsync|...`` update info, or None.

    appimagetool stores the update information in the ELF ``.upd_info``
    section (a NUL-padded ASCII string; verified against upstream
    ``appimageupdatetool-x86_64.AppImage`` 2.0.0-alpha-1-20251018, where
    it reads ``gh-releases-zsync|AppImage|AppImageUpdate|...``). This
    replaces the earlier PVD-based approach: the ISO9660 payload is
    appended *after* the ELF image, so its Primary Volume Descriptor is
    not at a fixed offset. Used only to decide whether the
    ``appimageupdatetool`` delta path is viable; download URLs come from
    the release API, not here. Any parse failure returns None (caller
    falls back to full download).
    """
    try:
        with open(path, "rb") as f:
            headers = _elf_section_headers(f)
            section = _find_upd_info_section(f, headers)
            if section is None:
                return None
            f.seek(section.offset)
            raw = f.read(section.size)
        end = raw.find(b"\x00")
        if end != -1:
            raw = raw[:end]
        value = raw.decode("ascii", errors="strict").strip()
    except (OSError, UnicodeDecodeError, struct.error, ValueError):
        return None
    if not value or "|" not in value:
        return None
    return value
