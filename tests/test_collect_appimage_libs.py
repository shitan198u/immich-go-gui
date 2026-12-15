"""Unit tests for scripts/collect_appimage_libs.py."""

from pathlib import Path
from unittest.mock import patch

from scripts.collect_appimage_libs import (
    APPIMAGE_EXCLUDELIST,
    HOST_DESKTOP_EXCLUDELIST,
    collect_appimage_libs,
    parse_excludelist,
    parse_ldd_mapping,
    parse_readelf_needed,
)


def test_parse_readelf_needed():
    sample = """
Dynamic section at offset 0x1000 contains 5 entries:
  Tag        Type                         Name/Value
 0x0000000000000001 (NEEDED)             Shared library: [libxkbcommon-x11.so.0]
 0x0000000000000001 (NEEDED)             Shared library: [libxcb-cursor.so.0]
 0x0000000000000001 (NEEDED)             Shared library: [libc.so.6]
"""
    assert parse_readelf_needed(sample) == [
        "libxkbcommon-x11.so.0",
        "libxcb-cursor.so.0",
        "libc.so.6",
    ]


def test_parse_ldd_mapping():
    sample = """
\tlinux-vdso.so.1 (0x00007fff)
\tlibxkbcommon-x11.so.0 => /lib/x86_64-linux-gnu/libxkbcommon-x11.so.0 (0x00007f01)
\tlibmissing.so.1 => not found
\t/lib64/ld-linux-x86-64.so.2 (0x00007f02)
"""
    assert parse_ldd_mapping(sample) == {
        "libxkbcommon-x11.so.0": "/lib/x86_64-linux-gnu/libxkbcommon-x11.so.0"
    }


def test_parse_excludelist(tmp_path: Path):
    excl_file = tmp_path / "excludelist"
    excl_file.write_text(
        "# comment line\n\nlibc.so.6\nlibGL.so.1 # inline comment\n",
        encoding="utf-8",
    )
    assert parse_excludelist(excl_file) == {"libc.so.6", "libGL.so.1"}


def test_collect_appimage_libs_bundles_only_non_excluded_transitive_libs(
    tmp_path: Path,
):
    bin_dir = tmp_path / "AppDir" / "usr" / "bin"
    lib_dir = tmp_path / "AppDir" / "usr" / "lib"
    plugins_dir = bin_dir / "PySide6" / "qt-plugins"
    (plugins_dir / "platforms").mkdir(parents=True)
    (plugins_dir / "platformthemes").mkdir(parents=True)

    app_bin = bin_dir / "Immich-Go-GUI"
    app_bin.write_bytes(b"\x7fELFmain")
    app_bin.chmod(0o755)

    bundled_qt = bin_dir / "PySide6" / "libQt6Core.so.6"
    bundled_qt.write_bytes(b"\x7fELFqtcore")

    qxcb = plugins_dir / "platforms" / "libqxcb.so"
    qxcb.write_bytes(b"\x7fELFqxcb")

    # platformthemes/libqgtk3.so must be ignored so GTK/Cairo/Pango are not pulled in
    qgtk3 = plugins_dir / "platformthemes" / "libqgtk3.so"
    qgtk3.write_bytes(b"\x7fELFqgtk3")

    host_dir = tmp_path / "host_libs"
    host_dir.mkdir()
    host_xkb_x11 = host_dir / "libxkbcommon-x11.so.0.0.0"
    host_xkb_x11.write_bytes(b"\x7fELFxkbx11")
    host_xkb = host_dir / "libxkbcommon.so.0.0.0"
    host_xkb.write_bytes(b"\x7fELFxkb")
    host_glib = host_dir / "libglib-2.0.so.0"
    host_glib.write_bytes(b"\x7fELFglib")
    host_gtk = host_dir / "libgtk-3.so.0"
    host_gtk.write_bytes(b"\x7fELFgtk")
    host_libc = host_dir / "libc.so.6"
    host_libc.write_bytes(b"\x7fELFlibc")

    needed_by_path = {
        app_bin: ["libQt6Core.so.6", "libc.so.6"],
        bundled_qt: ["libglib-2.0.so.0", "libc.so.6"],
        qxcb: ["libQt6Core.so.6", "libxkbcommon-x11.so.0", "libc.so.6"],
        qgtk3: ["libgtk-3.so.0"],
        lib_dir / "libxkbcommon-x11.so.0": ["libxkbcommon.so.0", "libc.so.6"],
        lib_dir / "libxkbcommon.so.0": ["libc.so.6"],
    }
    ldd_map = {
        "libxkbcommon-x11.so.0": str(host_xkb_x11),
        "libxkbcommon.so.0": str(host_xkb),
        "libglib-2.0.so.0": str(host_glib),
        "libgtk-3.so.0": str(host_gtk),
        "libc.so.6": str(host_libc),
    }

    with (
        patch(
            "scripts.collect_appimage_libs._get_direct_needed",
            side_effect=lambda p: needed_by_path.get(p, []),
        ),
        patch(
            "scripts.collect_appimage_libs._get_ldd_map",
            return_value=ldd_map,
        ),
    ):
        copied = collect_appimage_libs(bin_dir=bin_dir, lib_dir=lib_dir)

    assert copied == ["libxkbcommon-x11.so.0", "libxkbcommon.so.0"]
    assert (lib_dir / "libxkbcommon-x11.so.0").is_file()
    assert (lib_dir / "libxkbcommon.so.0").is_file()
    for excluded in (
        "libc.so.6",
        "libglib-2.0.so.0",
        "libgtk-3.so.0",
        "libQt6Core.so.6",
    ):
        assert not (lib_dir / excluded).exists()
    assert "libc.so.6" in APPIMAGE_EXCLUDELIST
    assert "libglib-2.0.so.0" in HOST_DESKTOP_EXCLUDELIST


def test_collect_appimage_libs_scans_preexisting_dest_libraries(tmp_path: Path):
    bin_dir = tmp_path / "AppDir" / "usr" / "bin"
    lib_dir = tmp_path / "AppDir" / "usr" / "lib"
    bin_dir.mkdir(parents=True)
    lib_dir.mkdir(parents=True)

    app_bin = bin_dir / "Immich-Go-GUI"
    app_bin.write_bytes(b"\x7fELFmain")
    app_bin.chmod(0o755)

    # Pre-existing library in lib_dir that depends on libB
    preexisting_a = lib_dir / "libA.so.1"
    preexisting_a.write_bytes(b"\x7fELFpreA")

    host_dir = tmp_path / "host_libs"
    host_dir.mkdir()
    host_b = host_dir / "libB.so.2"
    host_b.write_bytes(b"\x7fELFB")

    needed_by_path = {
        app_bin: ["libA.so.1"],
        preexisting_a: ["libB.so.2"],
        lib_dir / "libB.so.2": [],
    }
    ldd_map = {"libB.so.2": str(host_b)}

    with (
        patch(
            "scripts.collect_appimage_libs._get_direct_needed",
            side_effect=lambda p: needed_by_path.get(p, []),
        ),
        patch(
            "scripts.collect_appimage_libs._get_ldd_map",
            return_value=ldd_map,
        ),
    ):
        copied = collect_appimage_libs(bin_dir=bin_dir, lib_dir=lib_dir)

    assert copied == ["libA.so.1", "libB.so.2"]
    assert (lib_dir / "libB.so.2").is_file()
