#!/usr/bin/env bash
set -euo pipefail

VERSION="${1:?Usage: verify_packaged_linux.sh <version> [screenshot_dir]}"
SCREENSHOT_DIR="${2:-/tmp/smoke-screenshots}"

mkdir -p "$SCREENSHOT_DIR"
chmod 777 "$SCREENSHOT_DIR"
SHOT_ABS_DIR="$(cd "$SCREENSHOT_DIR" && pwd)"

echo "=== 1. Standalone binary smoke tests (app.dist/Immich-Go-GUI) ==="
QT_QPA_PLATFORM=offscreen app.dist/Immich-Go-GUI --self-test
IMMICH_GO_GUI_HEADLESS=1 xvfb-run -a app.dist/Immich-Go-GUI \
  --smoke-test-gui --smoke-screenshot "$SHOT_ABS_DIR/linux-standalone.png"
test -s "$SHOT_ABS_DIR/linux-standalone.png"
IMMICH_GO_GUI_HEADLESS=1 xvfb-run -a app.dist/Immich-Go-GUI --smoke-test-terminal

echo "=== 2. Portable archive extraction & smoke tests (.tar.gz) ==="
TARBALL="Immich-Go-GUI-$VERSION-Linux-x86_64-Portable.tar.gz"
PORTABLE_DIR="$(mktemp -d /tmp/immich-portable-XXXXXX)"
cleanup_portable() {
  rm -rf "$PORTABLE_DIR"
}
trap cleanup_portable EXIT

tar -xzf "$TARBALL" -C "$PORTABLE_DIR"
test -x "$PORTABLE_DIR/Immich-Go-GUI"
QT_QPA_PLATFORM=offscreen "$PORTABLE_DIR/Immich-Go-GUI" --self-test
IMMICH_GO_GUI_HEADLESS=1 xvfb-run -a "$PORTABLE_DIR/Immich-Go-GUI" \
  --smoke-test-gui --smoke-screenshot "$SHOT_ABS_DIR/linux-portable.png"
test -s "$SHOT_ABS_DIR/linux-portable.png"
IMMICH_GO_GUI_HEADLESS=1 xvfb-run -a "$PORTABLE_DIR/Immich-Go-GUI" --smoke-test-terminal
rm -rf "$PORTABLE_DIR"
trap - EXIT

echo "=== 3. AppImage extraction & runtime smoke tests ==="
APPIMAGE="Immich-Go-GUI-$VERSION-Linux-x86_64.AppImage"
test -x "$APPIMAGE"
QT_QPA_PLATFORM=offscreen xvfb-run -a "./$APPIMAGE" --appimage-extract-and-run --self-test
IMMICH_GO_GUI_HEADLESS=1 xvfb-run -a "./$APPIMAGE" --appimage-extract-and-run \
  --smoke-test-gui --smoke-screenshot "$SHOT_ABS_DIR/linux-appimage.png"
test -s "$SHOT_ABS_DIR/linux-appimage.png"
IMMICH_GO_GUI_HEADLESS=1 xvfb-run -a "./$APPIMAGE" --appimage-extract-and-run --smoke-test-terminal

if ! command -v docker >/dev/null 2>&1; then
  echo "ERROR: docker is required to test .deb and .rpm installation in clean containers" >&2
  exit 1
fi

DEB_FILE="Immich-Go-GUI-$VERSION-Linux-x86_64.deb"
RPM_FILE="Immich-Go-GUI-$VERSION-Linux-x86_64.rpm"

echo "=== 4. Clean Ubuntu 24.04 container: install & run $DEB_FILE ==="
docker run --rm \
  -v "$PWD:/dist:ro" \
  -v "$SHOT_ABS_DIR:/shots" \
  -e DEB_FILE="$DEB_FILE" \
  ubuntu:24.04 \
  bash -euo pipefail -c '
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    apt-get install -y -qq --no-install-recommends \
      xvfb libxkbcommon-x11-0 libxcb-cursor0 libegl1 libgl1 \
      libxcb-xinerama0 libxcb-icccm4 libxcb-image0 libxcb-keysyms1 \
      libxcb-render-util0 libxcb-shape0 libx11-xcb1 libxext6 libxrender1 \
      libxi6 libglib2.0-0 libdbus-1-3 libfontconfig1 libfreetype6
    dpkg -i "/dist/$DEB_FILE"
    test -x /opt/immich-go-gui/Immich-Go-GUI
    test -f /usr/share/applications/immich-go-gui.desktop
    test -f /usr/share/metainfo/immich-go-gui.metainfo.xml
    export XDG_RUNTIME_DIR=/tmp/runtime-root
    mkdir -p "$XDG_RUNTIME_DIR" && chmod 700 "$XDG_RUNTIME_DIR"
    unset WAYLAND_DISPLAY
    QT_QPA_PLATFORM=offscreen /opt/immich-go-gui/Immich-Go-GUI --self-test
    Xvfb :99 -screen 0 1280x900x24 >/tmp/xvfb.log 2>&1 &
    XVFB_PID=$!
    trap "kill $XVFB_PID 2>/dev/null || true" EXIT
    sleep 1
    DISPLAY=:99 IMMICH_GO_GUI_HEADLESS=1 /opt/immich-go-gui/Immich-Go-GUI \
      --smoke-test-gui --smoke-screenshot /shots/linux-deb-ubuntu24.png
    chmod a+r /shots/linux-deb-ubuntu24.png
  '
test -s "$SHOT_ABS_DIR/linux-deb-ubuntu24.png"

echo "=== 5. Clean Fedora 41 container: install & run $RPM_FILE ==="
docker run --rm \
  -v "$PWD:/dist:ro" \
  -v "$SHOT_ABS_DIR:/shots" \
  -e RPM_FILE="$RPM_FILE" \
  fedora:41 \
  bash -euo pipefail -c '
    dnf install -y -q \
      xorg-x11-server-Xvfb libxkbcommon-x11 xcb-util-cursor xcb-util-wm \
      xcb-util-image xcb-util-keysyms xcb-util-renderutil libxcb \
      libglvnd-egl libglvnd-glx libX11-xcb fontconfig freetype dbus-libs glib2
    dnf install -y -q "/dist/$RPM_FILE"
    test -x /opt/immich-go-gui/Immich-Go-GUI
    test -f /usr/share/applications/immich-go-gui.desktop
    test -f /usr/share/metainfo/immich-go-gui.metainfo.xml
    export XDG_RUNTIME_DIR=/tmp/runtime-root
    mkdir -p "$XDG_RUNTIME_DIR" && chmod 700 "$XDG_RUNTIME_DIR"
    unset WAYLAND_DISPLAY
    QT_QPA_PLATFORM=offscreen /opt/immich-go-gui/Immich-Go-GUI --self-test
    Xvfb :99 -screen 0 1280x900x24 >/tmp/xvfb.log 2>&1 &
    XVFB_PID=$!
    trap "kill $XVFB_PID 2>/dev/null || true" EXIT
    sleep 1
    DISPLAY=:99 IMMICH_GO_GUI_HEADLESS=1 /opt/immich-go-gui/Immich-Go-GUI \
      --smoke-test-gui --smoke-screenshot /shots/linux-rpm-fedora41.png
    chmod a+r /shots/linux-rpm-fedora41.png
  '
test -s "$SHOT_ABS_DIR/linux-rpm-fedora41.png"

echo "All Linux standalone & packaged deliverable checks passed!"
