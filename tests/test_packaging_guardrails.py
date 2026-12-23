"""Packaging guardrails: enforce packaging configuration invariants to prevent
subpackage flattening, missing assets, and broken installer scripts.

These tests are intentionally Qt-free and pure-Python so they run fast in CI
and catch packaging regressions early.
"""

import re
import xml.etree.ElementTree as ET
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGING_ROOT = REPO_ROOT / "packaging"
LINUX_PKG_ROOT = PACKAGING_ROOT / "linux"
WINDOWS_PKG_ROOT = PACKAGING_ROOT / "windows"


def test_nfpm_yaml_no_trailing_slash_on_directory_destinations():
    """nfpm 2.47.0+ flattens directory copies if dst ends with a trailing slash.

    This test enforces that directory mappings in packaging/linux/nfpm.yaml do
    not end with a trailing slash, preventing Qt and Shiboken shared object
    flattening.
    """
    nfpm_path = LINUX_PKG_ROOT / "nfpm.yaml"
    assert nfpm_path.is_file(), f"Missing {nfpm_path}"

    content = nfpm_path.read_text(encoding="utf-8")
    lines = content.splitlines()

    in_contents = False
    current_entry = {}
    entries = []

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("contents:"):
            in_contents = True
            continue
        if in_contents:
            if stripped.startswith("- src:"):
                if current_entry:
                    entries.append(current_entry)
                current_entry = {"src": stripped.split(":", 1)[1].strip()}
            elif stripped.startswith("dst:") and current_entry:
                current_entry["dst"] = stripped.split(":", 1)[1].strip()
            elif (
                stripped and not stripped.startswith("#") and not line.startswith("  ")
            ):
                # End of contents block
                in_contents = False

    if current_entry:
        entries.append(current_entry)

    assert entries, "No entries parsed from nfpm.yaml contents block"

    for entry in entries:
        src = entry.get("src", "")
        dst = entry.get("dst", "")

        # Target destinations must not end with a trailing slash
        assert not dst.endswith("/"), (
            f"nfpm destination '{dst}' must not end with a trailing slash '/' "
            f"(causes silent directory flattening in nfpm for src '{src}')"
        )
        assert dst.startswith("/"), f"nfpm destination '{dst}' must be an absolute path"


def test_nfpm_referenced_static_files_exist():
    """Verify that static files referenced in nfpm.yaml actually exist in the repo."""
    nfpm_path = LINUX_PKG_ROOT / "nfpm.yaml"
    content = nfpm_path.read_text(encoding="utf-8")

    # Match static files (exclude app.dist which is generated at build time)
    for match in re.finditer(r"src:\s*(\S+)", content):
        src_path_str = match.group(1)
        if "app.dist" in src_path_str:
            continue
        # Resolve relative to packaging/linux/
        resolved = (LINUX_PKG_ROOT / src_path_str).resolve()
        assert resolved.exists(), (
            f"File referenced in nfpm.yaml does not exist: {src_path_str} -> {resolved}"
        )


def test_linux_desktop_file_validity():
    """Verify packaging/linux/immich-go-gui.desktop contains required Desktop Entry keys."""
    desktop_path = LINUX_PKG_ROOT / "immich-go-gui.desktop"
    assert desktop_path.is_file(), f"Missing {desktop_path}"

    content = desktop_path.read_text(encoding="utf-8")
    assert "[Desktop Entry]" in content
    assert re.search(r"^Name\s*=\s*.+$", content, re.MULTILINE)
    assert re.search(r"^Exec\s*=\s*.+$", content, re.MULTILINE)
    assert re.search(r"^Icon\s*=\s*.+$", content, re.MULTILINE)
    assert re.search(r"^Type\s*=\s*Application$", content, re.MULTILINE)


def test_linux_appdata_xml_validity():
    """Verify packaging/linux/immich-go-gui.appdata.xml is well-formed XML with reverse-DNS ID."""
    appdata_path = LINUX_PKG_ROOT / "immich-go-gui.appdata.xml"
    assert appdata_path.is_file(), f"Missing {appdata_path}"

    # Static repository-controlled AppStream metadata file
    tree = ET.parse(appdata_path)
    root = tree.getroot()
    assert root.tag == "component"
    id_elem = root.find("id")
    assert id_elem is not None and id_elem.text == "io.github.shitan198u.immich-go-gui"
    dev_elem = root.find("developer")
    assert dev_elem is not None and dev_elem.get("id") == "io.github.shitan198u"


def test_nfpm_yaml_version_variable():
    """Verify nfpm.yaml uses ${VERSION} without bash parameter default syntax.

    Go os.ExpandEnv does not support ${VAR:-default} and will evaluate it to an
    empty string, causing packages to default to 0.0.0.
    """
    nfpm_path = LINUX_PKG_ROOT / "nfpm.yaml"
    content = nfpm_path.read_text(encoding="utf-8")
    match = re.search(r'^version:\s*"([^"]+)"', content, re.MULTILINE)
    assert match is not None, "Missing version in nfpm.yaml"
    ver_val = match.group(1)
    assert ver_val == "${VERSION}", (
        f"nfpm.yaml version must be strictly '${{VERSION}}', found '{ver_val}'"
    )
    assert ":-" not in ver_val, "nfpm.yaml version must not use ':-' default expansion"


def test_nfpm_yaml_metadata_complete():
    """Verify nfpm.yaml contains all required metadata fields for DEB and RPM."""
    nfpm_path = LINUX_PKG_ROOT / "nfpm.yaml"
    content = nfpm_path.read_text(encoding="utf-8")
    assert re.search(r'^maintainer:\s*"[^"]+"', content, re.MULTILINE)
    assert re.search(r'^vendor:\s*"[^"]+"', content, re.MULTILINE)
    assert re.search(r'^homepage:\s*"[^"]+"', content, re.MULTILINE)
    assert re.search(r'^license:\s*"[^"]+"', content, re.MULTILINE)
    assert re.search(r'^section:\s*"[^"]+"', content, re.MULTILINE)
    assert re.search(r'^priority:\s*"[^"]+"', content, re.MULTILINE)


def test_nfpm_yaml_deb_fields_metadata():
    """Verify deb metadata is defined without duplicating top-level Debian control fields."""
    nfpm_path = LINUX_PKG_ROOT / "nfpm.yaml"
    content = nfpm_path.read_text(encoding="utf-8")
    assert re.search(r'^maintainer:\s*"[^"]+"', content, re.MULTILINE)
    assert re.search(r'^homepage:\s*"[^"]+"', content, re.MULTILINE)
    assert "deb:" in content
    deb_section = content.split("deb:", 1)[1].split("\nrpm:", 1)[0]
    assert re.search(r"^\s+Author:\s*.+$", deb_section, re.MULTILINE)
    assert re.search(r"^\s+License:\s*.+$", deb_section, re.MULTILINE)
    for forbidden_dup in (
        "Maintainer",
        "Homepage",
        "Section",
        "Priority",
        "Version",
        "Architecture",
        "Package",
    ):
        assert not re.search(rf"^\s+{forbidden_dup}\s*:", deb_section, re.MULTILINE), (
            f"deb.fields must not duplicate top-level field '{forbidden_dup}'"
        )


def test_nfpm_yaml_contents_include_metainfo_and_licenses():
    """Verify nfpm.yaml includes AppStream metadata, desktop, icons, and licenses."""
    nfpm_path = LINUX_PKG_ROOT / "nfpm.yaml"
    content = nfpm_path.read_text(encoding="utf-8")

    expected_dsts = [
        "/opt/immich-go-gui",
        "/usr/share/pixmaps/immich-go-gui.png",
        "/usr/share/icons/hicolor/512x512/apps/immich-go-gui.png",
        "/usr/share/applications/immich-go-gui.desktop",
        "/usr/share/metainfo/io.github.shitan198u.immich-go-gui.metainfo.xml",
        "/usr/share/doc/immich-go-gui/copyright",
        "/usr/share/licenses/immich-go-gui/LICENSE",
    ]
    for dst in expected_dsts:
        assert f"dst: {dst}" in content, f"Missing destination in nfpm.yaml: {dst}"


def test_linux_metainfo_xml_validity_and_completeness():
    """Verify AppStream metainfo XML is well-formed and contains required metadata."""
    metainfo_path = LINUX_PKG_ROOT / "immich-go-gui.metainfo.xml"
    assert metainfo_path.is_file(), f"Missing {metainfo_path}"

    tree = ET.parse(metainfo_path)
    root = tree.getroot()
    assert root.tag == "component"

    id_elem = root.find("id")
    assert id_elem is not None and id_elem.text == "io.github.shitan198u.immich-go-gui"

    name_elem = root.find("name")
    assert name_elem is not None and name_elem.text == "Immich-Go GUI"

    summary_elem = root.find("summary")
    assert summary_elem is not None and summary_elem.text

    proj_license = root.find("project_license")
    assert proj_license is not None and proj_license.text == "MIT"

    meta_license = root.find("metadata_license")
    assert meta_license is not None and meta_license.text

    dev_elem = root.find("developer")
    assert dev_elem is not None, "Missing <developer> element in metainfo.xml"
    assert dev_elem.get("id") == "io.github.shitan198u"
    dev_name = dev_elem.find("name")
    assert dev_name is not None and dev_name.text, "Missing developer <name>"

    launchable = root.find("launchable")
    assert launchable is not None and launchable.text == "immich-go-gui.desktop"


def test_linux_desktop_single_main_category():
    """Ensure .desktop file specifies a single FreeDesktop main category."""
    desktop_path = LINUX_PKG_ROOT / "immich-go-gui.desktop"
    content = desktop_path.read_text(encoding="utf-8")
    match = re.search(r"^Categories\s*=\s*(.+)$", content, re.MULTILINE)
    assert match is not None, "Missing Categories key in .desktop file"
    cats = [c for c in match.group(1).strip().split(";") if c]
    main_categories = {
        "AudioVideo",
        "Audio",
        "Video",
        "Development",
        "Education",
        "Game",
        "Graphics",
        "Network",
        "Office",
        "Science",
        "Settings",
        "System",
        "Utility",
    }
    present_main = [c for c in cats if c in main_categories]
    assert len(present_main) == 1, (
        f"Expected exactly 1 main category in .desktop Categories, found {present_main}"
    )


def test_license_file_is_regular_mit_copy():
    """Ensure LICENSE is a regular file (not a symlink) matching LICENSE.txt."""
    license_path = REPO_ROOT / "LICENSE"
    license_txt_path = REPO_ROOT / "LICENSE.txt"
    assert license_path.is_file()
    assert not license_path.is_symlink(), (
        "LICENSE must be a regular file so GitHub Licensee detects MIT instead of NOASSERTION"
    )
    assert license_path.read_text(encoding="utf-8") == license_txt_path.read_text(
        encoding="utf-8"
    )


def test_appimage_build_conventions():
    """Verify AppImage build uses AppImageHub-compliant naming, appdata, and lib bundling."""
    action_yml = (
        REPO_ROOT / ".github" / "actions" / "build-and-verify" / "action.yml"
    ).read_text(encoding="utf-8")
    assert "Immich-Go-GUI-$BUILD_VERSION-x86_64.AppImage" in action_yml
    assert "-Linux-x86_64.AppImage" not in action_yml
    assert "scripts/collect_appimage_libs.py" in action_yml
    assert "io.github.shitan198u.immich-go-gui.appdata.xml" in action_yml

    verify_sh = (REPO_ROOT / "scripts" / "verify_packaged_linux.sh").read_text(
        encoding="utf-8"
    )
    assert "Immich-Go-GUI-$VERSION-x86_64.AppImage" in verify_sh
    assert "-Linux-x86_64.AppImage" not in verify_sh


def test_windows_installer_iss_preserves_subdirectories():
    """Verify Inno Setup script includes flags to recurse subdirectories."""
    iss_path = WINDOWS_PKG_ROOT / "installer.iss"
    assert iss_path.is_file(), f"Missing {iss_path}"

    content = iss_path.read_text(encoding="utf-8")
    match = re.search(
        r'Source:\s*"app\.dist\\?\*".*Flags:\s*(.*)', content, re.IGNORECASE
    )
    assert match, "Source directive for app.dist not found in installer.iss"
    flags = match.group(1).lower()
    assert "recursesubdirs" in flags, "Inno Setup must include 'recursesubdirs' flag"
    assert "createallsubdirs" in flags, (
        "Inno Setup must include 'createallsubdirs' flag"
    )


def test_windows_installer_iss_metadata():
    """Verify Inno Setup script contains publisher, URLs, icon, and version metadata."""
    iss_path = WINDOWS_PKG_ROOT / "installer.iss"
    content = iss_path.read_text(encoding="utf-8")

    assert re.search(r"^AppPublisher\s*=\s*.+$", content, re.MULTILINE)
    assert re.search(r"^AppPublisherURL\s*=\s*.+$", content, re.MULTILINE)
    assert re.search(r"^AppSupportURL\s*=\s*.+$", content, re.MULTILINE)
    assert re.search(r"^AppUpdatesURL\s*=\s*.+$", content, re.MULTILINE)
    assert re.search(r"^LicenseFile\s*=\s*.+$", content, re.MULTILINE)
    assert re.search(r"^SetupIconFile\s*=\s*.+$", content, re.MULTILINE)
    assert re.search(r"^VersionInfoVersion\s*=\s*.+$", content, re.MULTILINE)
    assert re.search(r"^VersionInfoProductName\s*=\s*.+$", content, re.MULTILINE)
    assert re.search(r"^VersionInfoProductTextVersion\s*=\s*.+$", content, re.MULTILINE)
    assert re.search(r"^VersionInfoCompany\s*=\s*.+$", content, re.MULTILINE)


def test_alacritty_pty_crate_and_nuitka_bundling_present():
    """Verify crates/alacritty_pty exists, is wired in pyproject.toml and app.py Nuitka pragmas."""
    crate_dir = REPO_ROOT / "crates" / "alacritty_pty"
    assert (crate_dir / "Cargo.toml").is_file()
    assert (crate_dir / "pyproject.toml").is_file()
    assert (crate_dir / "src" / "lib.rs").is_file()

    pyproject_text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert '"alacritty-pty"' in pyproject_text
    assert 'alacritty-pty = { path = "crates/alacritty_pty" }' in pyproject_text

    app_text = (REPO_ROOT / "app.py").read_text(encoding="utf-8")
    assert "--include-package=alacritty_pty" in app_text


def test_dev_immich_harness_uses_isolated_defaults():
    """Verify scripts/e2e/dev_immich.sh isolates ports, compose project, and XDG_CONFIG_HOME."""
    dev_sh = REPO_ROOT / "scripts" / "e2e" / "dev_immich.sh"
    assert dev_sh.is_file()
    content = dev_sh.read_text(encoding="utf-8")
    assert 'DEV_PROJECT="${DEV_PROJECT:-immich-gui-dev}"' in content
    assert 'DEV_PORT="${DEV_PORT:-22840}"' in content
    assert "XDG_CONFIG_HOME" in content
    assert "provision_immich.sh" in content


def test_flatpak_manifest_and_wrappers():
    """Verify Flatpak manifest, wrappers, and sandbox permissions invariants."""
    import yaml

    flatpak_dir = LINUX_PKG_ROOT / "flatpak"
    manifest_path = flatpak_dir / "io.github.shitan198u.immich-go-gui.yml"
    gui_wrapper = flatpak_dir / "immich-go-gui-wrapper"

    assert manifest_path.is_file(), f"Missing {manifest_path}"
    assert gui_wrapper.is_file(), f"Missing {gui_wrapper}"

    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    assert isinstance(manifest, dict)
    assert manifest.get("id") == "io.github.shitan198u.immich-go-gui"
    assert manifest.get("runtime") == "org.freedesktop.Platform"
    assert str(manifest.get("runtime-version")) == "26.08"
    assert manifest.get("default-branch") == "stable"
    assert manifest.get("command") == "immich-go-gui"

    finish_args = set(manifest.get("finish-args", []))
    expected_args = {
        "--share=network",
        "--share=ipc",
        "--socket=wayland",
        "--socket=fallback-x11",
        "--device=dri",
        "--talk-name=org.freedesktop.secrets",
        "--talk-name=org.kde.StatusNotifierWatcher",
        "--talk-name=org.freedesktop.Notifications",
        "--filesystem=home",
        "--env=QT_QPA_PLATFORMTHEME=xdgdesktopportal",
    }
    assert expected_args <= finish_args, (
        f"Missing required finish-args: {expected_args - finish_args}"
    )
    assert "--socket=x11" not in finish_args
    assert "--persist=.immich-go-gui" not in finish_args
    for disallowed_fs in (
        "--filesystem=/mnt:ro",
        "--filesystem=/media:ro",
        "--filesystem=/run/media:ro",
    ):
        assert disallowed_fs not in finish_args

    assert [m.get("name") for m in manifest.get("modules", [])] == ["immich-go-gui"]
    assert not (flatpak_dir / "alacritty-wrapper").exists()

    for module in manifest.get("modules", []):
        for source in module.get("sources", []):
            sha256 = source.get("sha256")
            if sha256 is not None:
                assert re.fullmatch(r"[0-9a-f]{64}", str(sha256)), (
                    f"Invalid SHA-256 digest in {manifest_path}: {sha256!r}"
                )

    wrapper_text = gui_wrapper.read_text(encoding="utf-8")
    assert "IMMICH_GO_GUI_ORIG_LD_LIBRARY_PATH" in wrapper_text
    assert "IMMICH_GO_GUI_UNSET_LD_LIBRARY_PATH" in wrapper_text


def test_flatpak_build_and_verify_wiring():
    """Verify build_flatpak.sh and Linux verification script wire Flatpak bundles."""
    build_sh = (REPO_ROOT / "scripts" / "build_flatpak.sh").read_text(encoding="utf-8")
    assert "Immich-Go-GUI-$VERSION-Linux-x86_64.flatpak" in build_sh
    assert "--default-branch=stable" in build_sh
    assert "flatpak build-bundle" in build_sh
    assert "system tray access" in build_sh
    assert "desktop notifications" in build_sh
    assert "nmcli and iwconfig" in build_sh
    assert 'RELEASE_TAG="${3:-}"' in build_sh
    assert "releases/tag/{release_tag}" in build_sh

    verify_sh = (REPO_ROOT / "scripts" / "verify_packaged_linux.sh").read_text(
        encoding="utf-8"
    )
    assert "Immich-Go-GUI-$VERSION-Linux-x86_64.flatpak" in verify_sh
    assert "--smoke-test-terminal" in verify_sh
    assert "usr/lib/libxkbcommon-x11.so.0" in verify_sh

    action_yml = (
        REPO_ROOT / ".github" / "actions" / "build-and-verify" / "action.yml"
    ).read_text(encoding="utf-8")
    assert "org.freedesktop.Platform//26.08" in action_yml
    assert "PORTABLE_STAGE/usr/lib" in action_yml
    assert "RELEASE_TAG: ${{ inputs.release-tag }}" in action_yml
    assert (
        'bash scripts/build_flatpak.sh "$BUILD_VERSION" AppDir "$RELEASE_TAG"'
        in action_yml
    )

    release_yml = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(
        encoding="utf-8"
    )
    assert (
        "release-tag: ${{ needs.prepare-release.outputs.release_tag }}" in release_yml
    )

    import xml.etree.ElementTree as ET

    for meta_name in ("immich-go-gui.metainfo.xml", "immich-go-gui.appdata.xml"):
        root = ET.parse(LINUX_PKG_ROOT / meta_name).getroot()
        assert root.findall("./screenshots/screenshot"), (
            f"Missing screenshots in {meta_name}"
        )
        assert root.findall("./releases/release"), f"Missing releases in {meta_name}"
