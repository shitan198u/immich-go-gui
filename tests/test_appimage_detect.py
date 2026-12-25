"""Unit tests for core.appimage_detect (Qt-free)."""

import os

import pytest

from core.appimage_detect import (
    appimage_update_capable,
    get_appimage_info,
    read_appimage_update_info,
)


def _write_file(path, content=b"fake appimage"):
    path.write_bytes(content)
    return path


def test_env_detection_resolves_symlink(tmp_path, monkeypatch):
    real = _write_file(tmp_path / "real.AppImage")
    link = tmp_path / "link.AppImage"
    link.symlink_to(real)
    monkeypatch.setenv("APPIMAGE", str(link))
    info = get_appimage_info()
    assert info is not None
    assert info.path == real.resolve()


def test_stale_appimage_env_returns_none(tmp_path, monkeypatch):
    monkeypatch.setenv("APPIMAGE", str(tmp_path / "does-not-exist.AppImage"))
    assert get_appimage_info() is None


def test_empty_appimage_env_returns_none(monkeypatch):
    monkeypatch.setenv("APPIMAGE", "  ")
    assert get_appimage_info() is None


def test_no_env_normal_exe_returns_none():
    assert get_appimage_info(environ={}, exe_path="/usr/bin/python3") is None


def test_proc_exe_mount_returns_none_no_fabrication():
    mounted = "/tmp/.mount_ImmichXXXXxx/usr/bin/Immich-Go-GUI"
    assert get_appimage_info(environ={}, proc_exe=mounted) is None


def test_extracted_squashfs_root_returns_none():
    exe = "/home/user/AppImages/squashfs-root/AppRun"
    assert get_appimage_info(environ={}, exe_path=exe) is None


def test_appimage_update_capable_writable(tmp_path, monkeypatch):
    real = _write_file(tmp_path / "app.AppImage")
    monkeypatch.setenv("APPIMAGE", str(real))
    assert appimage_update_capable() is True


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission semantics")
def test_appimage_update_capable_read_only_parent(tmp_path, monkeypatch):
    real = _write_file(tmp_path / "app.AppImage")
    monkeypatch.setenv("APPIMAGE", str(real))
    os.chmod(tmp_path, 0o555)
    try:
        assert appimage_update_capable() is False
    finally:
        os.chmod(tmp_path, 0o755)


def test_appimage_update_capable_not_appimage():
    assert appimage_update_capable(environ={}, exe_path="/usr/bin/python3") is False


def _make_minimal_appimage(path, update_info: str | None):
    """Build a fake ELF64 AppImage with a .upd_info section (or without)."""
    import struct

    shstrtab = b"\x00.upd_info\x00.shstrtab\x00"
    upd_name_off = 1
    shstr_name_off = len(b"\x00.upd_info\x00")
    # Layout: 64-byte ELF header, then .upd_info data, then .shstrtab data,
    # then section headers (null, .upd_info, .shstrtab).
    upd_off = 64
    upd_data = b""
    if update_info is not None:
        upd_data = update_info.encode("ascii") + b"\x00" * 16
    shstrtab_off = upd_off + len(upd_data)
    shoff = shstrtab_off + len(shstrtab)
    shentsize = 64

    def _sh(name_off, sh_type, offset, size, link=0):
        return struct.pack(
            "<IIQQQQIIQQ", name_off, sh_type, 0, 0, offset, size, link, 0, 1, 0
        )

    data = bytearray(shoff + 3 * shentsize)
    data[0:4] = b"\x7fELF"
    data[4] = 2  # ELFCLASS64
    data[5] = 1  # little-endian
    struct.pack_into("<H", data, 0x10, 2)  # e_type
    struct.pack_into("<H", data, 0x12, 62)  # e_machine
    struct.pack_into("<Q", data, 0x20, 0)  # e_phoff
    struct.pack_into("<Q", data, 0x28, shoff)  # e_shoff
    struct.pack_into("<H", data, 0x34, 64)  # e_ehsize
    struct.pack_into("<H", data, 0x3A, 64)  # e_shentsize
    struct.pack_into("<H", data, 0x3C, 3)  # e_shnum
    struct.pack_into("<H", data, 0x3E, 2)  # e_shstrndx
    if update_info is not None:
        data[upd_off : upd_off + len(upd_data)] = upd_data
    data[shstrtab_off : shstrtab_off + len(shstrtab)] = shstrtab
    sections = [
        b"\x00" * shentsize,
        _sh(upd_name_off, 1, upd_off, len(upd_data), link=2),
        _sh(shstr_name_off, 3, shstrtab_off, len(shstrtab)),
    ]
    for i, section in enumerate(sections):
        data[shoff + i * shentsize : shoff + (i + 1) * shentsize] = section
    path.write_bytes(bytes(data))
    return path


def test_read_appimage_update_info_parses_zsync(tmp_path):
    path = _make_minimal_appimage(
        tmp_path / "app.AppImage",
        "zsync|https://example.invalid/releases/download/v1.2.3/app.AppImage.zsync",
    )
    assert read_appimage_update_info(path) == (
        "zsync|https://example.invalid/releases/download/v1.2.3/app.AppImage.zsync"
    )


def test_read_appimage_update_info_absent(tmp_path):
    path = _make_minimal_appimage(tmp_path / "app.AppImage", None)
    assert read_appimage_update_info(path) is None


def test_read_appimage_update_info_non_appimage(tmp_path):
    path = _write_file(tmp_path / "plain.bin", b"not an elf at all")
    assert read_appimage_update_info(path) is None


def test_read_appimage_update_info_missing_file(tmp_path):
    assert read_appimage_update_info(tmp_path / "nope.AppImage") is None


def test_read_appimage_update_info_rejects_big_endian(tmp_path):
    path = _make_minimal_appimage(
        tmp_path / "be.AppImage",
        "zsync|https://example.invalid/be.zsync",
    )
    raw = bytearray(path.read_bytes())
    raw[5] = 2  # ELFDATA2MSB
    path.write_bytes(bytes(raw))
    assert read_appimage_update_info(path) is None


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission semantics")
def test_appimage_update_capable_non_searchable_parent(tmp_path, monkeypatch):
    if os.geteuid() == 0:
        pytest.skip("root ignores directory search bits")
    real = _write_file(tmp_path / "app.AppImage")
    monkeypatch.setenv("APPIMAGE", str(real))
    os.chmod(tmp_path, 0o666)
    try:
        assert appimage_update_capable() is False
    finally:
        os.chmod(tmp_path, 0o755)


def test_restore_appimage_ld_library_path():
    from core.appimage_detect import restore_appimage_ld_library_path

    # Unset marker removes LD_LIBRARY_PATH and strips both markers.
    unset_env = restore_appimage_ld_library_path(
        {
            "LD_LIBRARY_PATH": "/tmp/.mount_OLD/usr/lib",
            "IMMICH_GO_GUI_UNSET_LD_LIBRARY_PATH": "1",
            "IMMICH_GO_GUI_ORIG_LD_LIBRARY_PATH": "/usr/local/lib",
            "PATH": "/usr/bin",
        }
    )
    assert "LD_LIBRARY_PATH" not in unset_env
    assert "IMMICH_GO_GUI_UNSET_LD_LIBRARY_PATH" not in unset_env
    assert "IMMICH_GO_GUI_ORIG_LD_LIBRARY_PATH" not in unset_env
    assert unset_env["PATH"] == "/usr/bin"

    # Orig marker restores the caller's original LD_LIBRARY_PATH.
    orig_env = restore_appimage_ld_library_path(
        {
            "LD_LIBRARY_PATH": "/tmp/.mount_OLD/usr/lib:/opt/lib",
            "IMMICH_GO_GUI_ORIG_LD_LIBRARY_PATH": "/opt/lib",
        }
    )
    assert orig_env["LD_LIBRARY_PATH"] == "/opt/lib"
    assert "IMMICH_GO_GUI_ORIG_LD_LIBRARY_PATH" not in orig_env


def test_appimage_update_capable_rejects_read_only_file(tmp_path, monkeypatch):
    target = _write_file(tmp_path / "app.AppImage").resolve()
    monkeypatch.setattr(
        "core.appimage_detect.os.access", lambda path, _mode: path != target
    )

    assert not appimage_update_capable(environ={"APPIMAGE": str(target)})


def test_appimage_env_rejects_directory_even_with_mount_hint(tmp_path):
    directory = tmp_path / "looks-like.AppImage"
    directory.mkdir()

    assert (
        get_appimage_info(
            environ={"APPIMAGE": str(directory)}, proc_exe="/tmp/.mount_immich/AppRun"
        )
        is None
    )


@pytest.mark.parametrize("damage", ["truncated-section-table", "non-ascii-update-info"])
def test_read_appimage_update_info_rejects_malformed_elf(tmp_path, damage):
    path = _make_minimal_appimage(
        tmp_path / "app.AppImage", "zsync|https://example.invalid/app.AppImage.zsync"
    )
    data = path.read_bytes()
    if damage == "truncated-section-table":
        data = data[:-1]
    else:
        data = data.replace(b"zsync|h", b"zsync|\xff", 1)
    path.write_bytes(data)

    assert read_appimage_update_info(path) is None


def test_read_appimage_update_info_parses_elf32(tmp_path):
    """ELFCLASS32 headers (52-byte header, 40-byte entries) must parse too."""
    import struct

    shstrtab = b"\x00.upd_info\x00.shstrtab\x00"
    upd_off = 52
    info = "zsync|https://example.invalid/app.AppImage.zsync"
    upd_data = info.encode("ascii") + b"\x00" * 16
    shstrtab_off = upd_off + len(upd_data)
    shoff = shstrtab_off + len(shstrtab)

    def _sh(name_off, sh_type, offset, size, link=0):
        return struct.pack(
            "<IIIIIIIIII", name_off, sh_type, 0, 0, offset, size, link, 0, 1, 0
        )

    data = bytearray(shoff + 3 * 40)
    data[0:4] = b"\x7fELF"
    data[4] = 1  # ELFCLASS32
    data[5] = 1  # little-endian
    struct.pack_into("<I", data, 0x20, shoff)
    struct.pack_into("<H", data, 0x2E, 40)  # e_shentsize
    struct.pack_into("<H", data, 0x30, 3)  # e_shnum
    struct.pack_into("<H", data, 0x32, 2)  # e_shstrndx
    data[upd_off : upd_off + len(upd_data)] = upd_data
    data[shstrtab_off : shstrtab_off + len(shstrtab)] = shstrtab
    sections = [
        b"\x00" * 40,
        _sh(1, 1, upd_off, len(upd_data), link=2),
        _sh(11, 3, shstrtab_off, len(shstrtab)),
    ]
    for i, section in enumerate(sections):
        data[shoff + i * 40 : shoff + (i + 1) * 40] = section
    path = tmp_path / "elf32.AppImage"
    path.write_bytes(bytes(data))

    assert read_appimage_update_info(path) == info


def test_read_appimage_update_info_truncated_never_raises(tmp_path):
    """Every truncation of a valid fixture must return None, not raise."""
    path = _make_minimal_appimage(
        tmp_path / "app.AppImage",
        "zsync|https://example.invalid/app.AppImage.zsync",
    )
    raw = path.read_bytes()
    for n in range(len(raw)):
        path.write_bytes(raw[:n])
        assert read_appimage_update_info(path) is None


@pytest.mark.parametrize("field", ["extended-shnum", "strtab-size", "upd-info-size"])
def test_read_appimage_update_info_rejects_oversized_elf_ranges(tmp_path, field):
    """Out-of-bounds ELF sizes must return None without allocating."""
    import struct

    path = _make_minimal_appimage(
        tmp_path / "huge.AppImage",
        "zsync|https://example.invalid/app.AppImage.zsync",
    )
    data = bytearray(path.read_bytes())
    shoff = struct.unpack_from("<Q", data, 0x28)[0]
    huge = 1 << 60
    if field == "extended-shnum":
        # e_shnum = SHN_UNDEF (0) with huge section-0 sh_size.
        struct.pack_into("<H", data, 0x3C, 0)
        struct.pack_into("<Q", data, shoff + 32, huge)
    elif field == "strtab-size":
        shstrndx = struct.unpack_from("<H", data, 0x3E)[0]
        struct.pack_into("<Q", data, shoff + shstrndx * 64 + 32, huge)
    else:
        # Section 1 is .upd_info in _make_minimal_appimage.
        struct.pack_into("<Q", data, shoff + 64 + 32, huge)
    path.write_bytes(bytes(data))

    assert read_appimage_update_info(path) is None


def test_read_appimage_update_info_enforces_in_bounds_section_caps(tmp_path):
    """Oversized in-bounds strtab (>1 MiB) and .upd_info (>64 KiB) return None."""
    from core import appimage_detect

    path = _make_minimal_appimage(
        tmp_path / "capped.AppImage",
        "zsync|https://github.com/a/b/releases/download/v1/app.AppImage.zsync",
    )
    assert read_appimage_update_info(path) is not None

    orig_strtab = appimage_detect._MAX_STRTAB_BYTES
    orig_upd = appimage_detect._MAX_UPD_INFO_BYTES
    try:
        appimage_detect._MAX_STRTAB_BYTES = 4
        assert read_appimage_update_info(path) is None
        appimage_detect._MAX_STRTAB_BYTES = orig_strtab
        appimage_detect._MAX_UPD_INFO_BYTES = 4
        assert read_appimage_update_info(path) is None
    finally:
        appimage_detect._MAX_STRTAB_BYTES = orig_strtab
        appimage_detect._MAX_UPD_INFO_BYTES = orig_upd
