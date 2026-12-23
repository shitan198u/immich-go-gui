#!/usr/bin/env bash
set -euo pipefail

VERSION="${1:?Usage: build_flatpak.sh <version> [app_dir] [release_tag]}"
APP_DIR="${2:-AppDir}"
RELEASE_TAG="${3:-}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
FLATPAK_PKG_DIR="$REPO_ROOT/packaging/linux/flatpak"
APP_ID="io.github.shitan198u.immich-go-gui"
OUTPUT_BUNDLE="$REPO_ROOT/Immich-Go-GUI-$VERSION-Linux-x86_64.flatpak"
FLATHUB_REPO_URL="https://dl.flathub.org/repo/flathub.flatpakrepo"

if [ ! -d "$APP_DIR/usr/bin" ] || [ ! -d "$APP_DIR/usr/lib" ]; then
  echo "ERROR: AppDir '$APP_DIR' must contain usr/bin and usr/lib (run collect_appimage_libs.py first)" >&2
  exit 1
fi
if [ ! -x "$APP_DIR/usr/bin/Immich-Go-GUI" ]; then
  echo "ERROR: Missing compiled binary at '$APP_DIR/usr/bin/Immich-Go-GUI'" >&2
  exit 1
fi

for cmd in flatpak python3; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "ERROR: required command '$cmd' not found" >&2
    exit 1
  fi
done

WORK_DIR="$(mktemp -d /tmp/immich-flatpak-build-XXXXXX)"
STAGE_DIR="$WORK_DIR/stage"
BUILD_DIR="$WORK_DIR/build"
OSTREE_REPO="$WORK_DIR/repo"
STATE_DIR="${FLATPAK_BUILDER_STATE_DIR:-${RUNNER_TEMP:-/tmp}/immich-flatpak-state}"

cleanup() {
  rm -rf "$WORK_DIR"
}
trap cleanup EXIT

mkdir -p "$STAGE_DIR" "$OSTREE_REPO" "$STATE_DIR"

cp "$FLATPAK_PKG_DIR/io.github.shitan198u.immich-go-gui.yml" "$STAGE_DIR/"
cp "$FLATPAK_PKG_DIR/immich-go-gui-wrapper" "$STAGE_DIR/"
cp "$REPO_ROOT/packaging/linux/immich-go-gui.desktop" "$STAGE_DIR/"
python3 - "$REPO_ROOT/packaging/linux/immich-go-gui.metainfo.xml" "$STAGE_DIR/immich-go-gui.metainfo.xml" "$VERSION" "$RELEASE_TAG" <<'PY'
import datetime
import re
import sys
import xml.etree.ElementTree as ET

src_path, dst_path, raw_version = sys.argv[1], sys.argv[2], sys.argv[3]
release_tag = sys.argv[4] if len(sys.argv) > 4 else ""
tree = ET.parse(src_path)
root = tree.getroot()

desc = root.find("description")
if desc is not None:
    p1 = ET.SubElement(desc, "p")
    p1.text = (
        "Flatpak runtime notes: command runs open in the embedded Alacritty PTY "
        "view inside the sandbox (no external terminal required), settings live under "
        "~/.var/app/io.github.shitan198u.immich-go-gui/config/immich-go-gui/, and "
        "managed immich-go binaries persist under "
        "~/.var/app/io.github.shitan198u.immich-go-gui/data/immich-go-gui/bin/."
    )
    p2 = ET.SubElement(desc, "p")
    p2.text = (
        "Flatpak permissions: grants network access, Wayland with fallback-x11 display "
        "access, DRI GPU rendering, system tray access (org.kde.StatusNotifierWatcher), "
        "desktop notifications (org.freedesktop.Notifications), Secret Service keyring "
        "access (falling back to secrets.toml if disabled), and read/write access to "
        "your home directory for user files. Inside Flatpak, nmcli and iwconfig are "
        "unavailable, so the Monitor's Only specific Wi-Fi policy cannot read the "
        "current SSID. The periodic network check (every 60 seconds) then pauses "
        "uploads, but this is not continuous: a scheduled run can start before the "
        "first check, and starting a run (including Run Now) clears the pause until "
        "the next check. Process-list activity detection also "
        "only sees processes inside the sandbox, not host applications. External and "
        "NAS drives (/mnt, /media, /run/media) work through the Browse portal dialog, "
        "or via Flatseal / "
        "`flatpak override --user --filesystem=/mnt/your-drive:ro "
        "io.github.shitan198u.immich-go-gui` for upload sources (omit `:ro` for "
        "writable Archive destinations)."
    )

clean_ver = re.sub(r"[^0-9A-Za-z.+~-]", ".", raw_version)
releases = root.find("releases")
if releases is None:
    releases = ET.SubElement(root, "releases")
releases.clear()
rel = ET.SubElement(
    releases,
    "release",
    {"version": clean_ver, "date": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")},
)
if "-pr." not in raw_version:
    url = ET.SubElement(rel, "url", {"type": "details"})
    url.text = (
        f"https://github.com/shitan198u/immich-go-gui/releases/tag/{release_tag}"
        if release_tag
        else f"https://github.com/shitan198u/immich-go-gui/releases/tag/v{raw_version}"
    )

ET.indent(tree, space="  ")
tree.write(dst_path, encoding="utf-8", xml_declaration=True)
PY
cp "$REPO_ROOT/immich-go-gui.png" "$STAGE_DIR/"
cp "$REPO_ROOT/LICENSE.txt" "$STAGE_DIR/"
cp -a "$APP_DIR" "$STAGE_DIR/AppDir"
chmod +x "$STAGE_DIR/immich-go-gui-wrapper"

BUILDER_CMD=()
if command -v flatpak-builder >/dev/null 2>&1; then
  BUILDER_CMD=(flatpak-builder)
elif flatpak info --user org.flatpak.Builder >/dev/null 2>&1 || flatpak info org.flatpak.Builder >/dev/null 2>&1; then
  BUILDER_CMD=(
    flatpak run
    "--filesystem=$WORK_DIR"
    "--filesystem=$STATE_DIR"
    org.flatpak.Builder
  )
else
  echo "ERROR: neither 'flatpak-builder' nor 'org.flatpak.Builder' is installed" >&2
  exit 1
fi

echo "Building Flatpak app ($APP_ID) from staged AppDir..."
"${BUILDER_CMD[@]}" \
  --user \
  --force-clean \
  --disable-rofiles-fuse \
  --default-branch=stable \
  --state-dir="$STATE_DIR" \
  --repo="$OSTREE_REPO" \
  "$BUILD_DIR" \
  "$STAGE_DIR/io.github.shitan198u.immich-go-gui.yml"

if command -v desktop-file-validate >/dev/null 2>&1; then
  desktop-file-validate "$BUILD_DIR/files/share/applications/$APP_ID.desktop"
fi
METAINFO_FILE="$BUILD_DIR/files/share/metainfo/$APP_ID.metainfo.xml"
if [ ! -f "$METAINFO_FILE" ]; then
  METAINFO_FILE="$BUILD_DIR/files/share/appdata/$APP_ID.appdata.xml"
fi
test -f "$METAINFO_FILE"
python3 - "$METAINFO_FILE" "$APP_ID" <<'PY'
import sys
import xml.etree.ElementTree as ET

metainfo_path, app_id = sys.argv[1], sys.argv[2]
root = ET.parse(metainfo_path).getroot()
launchable = root.find("launchable")
assert launchable is not None and launchable.text == f"{app_id}.desktop", (
    f"Unexpected launchable in {metainfo_path}: {None if launchable is None else launchable.text!r}"
)
icon = root.find("icon")
assert icon is not None and icon.text == app_id, (
    f"Unexpected icon in {metainfo_path}: {None if icon is None else icon.text!r}"
)
screenshots = root.findall("./screenshots/screenshot")
assert screenshots, f"Expected at least one screenshot in {metainfo_path}"
releases = root.findall("./releases/release")
assert releases, f"Expected at least one release entry in {metainfo_path}"
PY
if command -v appstreamcli >/dev/null 2>&1; then
  APPSTREAM_VER="$(appstreamcli --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+' | head -n1 || true)"
  if [ -n "$APPSTREAM_VER" ] && awk -v ver="$APPSTREAM_VER" 'BEGIN { split(ver, v, "."); exit !((v[1] > 0) || (v[1] == 0 && v[2] >= 16)) }'; then
    appstreamcli validate --no-net "$METAINFO_FILE"
  else
    echo "Skipping appstreamcli validate on legacy AppStream ${APPSTREAM_VER:-unknown} (requires >= 0.16 for vcs-browser)."
  fi
fi

echo "Bundling single-file Flatpak archive to $OUTPUT_BUNDLE..."
rm -f "$OUTPUT_BUNDLE"
flatpak build-bundle \
  --runtime-repo="$FLATHUB_REPO_URL" \
  "$OSTREE_REPO" \
  "$OUTPUT_BUNDLE" \
  "$APP_ID" \
  stable

test -s "$OUTPUT_BUNDLE"
echo "Built Flatpak bundle: $OUTPUT_BUNDLE ($(du -h "$OUTPUT_BUNDLE" | cut -f1))"
