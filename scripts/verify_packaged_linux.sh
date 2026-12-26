#!/usr/bin/env bash
set -euo pipefail

VERSION="${1:?Usage: verify_packaged_linux.sh <version> [screenshot_dir]}"
if [ -n "${2:-}" ]; then
  SCREENSHOT_DIR="$2"
  mkdir -p "$SCREENSHOT_DIR"
else
  SCREENSHOT_DIR="$(mktemp -d "${TMPDIR:-/tmp}/immich-smoke-screenshots-XXXXXX")"
fi
SHOT_ABS_DIR="$(cd "$SCREENSHOT_DIR" && pwd)"
echo "Saving smoke screenshots to $SHOT_ABS_DIR"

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
test -x "$PORTABLE_DIR/usr/bin/Immich-Go-GUI"
test -f "$PORTABLE_DIR/usr/lib/libxkbcommon-x11.so.0"
test -f "$PORTABLE_DIR/usr/lib/libxcb-cursor.so.0"
QT_QPA_PLATFORM=offscreen "$PORTABLE_DIR/Immich-Go-GUI" --self-test
IMMICH_GO_GUI_HEADLESS=1 xvfb-run -a "$PORTABLE_DIR/Immich-Go-GUI" \
  --smoke-test-gui --smoke-screenshot "$SHOT_ABS_DIR/linux-portable.png"
test -s "$SHOT_ABS_DIR/linux-portable.png"
IMMICH_GO_GUI_HEADLESS=1 xvfb-run -a "$PORTABLE_DIR/Immich-Go-GUI" --smoke-test-terminal
rm -rf "$PORTABLE_DIR"
trap - EXIT

echo "=== 3. AppImage extraction & runtime smoke tests ==="
APPIMAGE="Immich-Go-GUI-$VERSION-x86_64.AppImage"
test -x "$APPIMAGE"
QT_QPA_PLATFORM=offscreen xvfb-run -a "./$APPIMAGE" --appimage-extract-and-run --self-test
IMMICH_GO_GUI_HEADLESS=1 xvfb-run -a "./$APPIMAGE" --appimage-extract-and-run \
  --smoke-test-gui --smoke-screenshot "$SHOT_ABS_DIR/linux-appimage.png"
test -s "$SHOT_ABS_DIR/linux-appimage.png"
IMMICH_GO_GUI_HEADLESS=1 xvfb-run -a "./$APPIMAGE" --appimage-extract-and-run --smoke-test-terminal

echo "=== 3b. Flatpak bundle installation & runtime smoke tests (.flatpak) ==="
FLATPAK_FILE="Immich-Go-GUI-$VERSION-Linux-x86_64.flatpak"
test -s "$FLATPAK_FILE"
FLATPAK_ID="io.github.shitan198u.immich-go-gui"
if flatpak info --user "$FLATPAK_ID" >/dev/null 2>&1; then
  echo "ERROR: $FLATPAK_ID is already installed for --user; refusing to overwrite or uninstall an existing installation." >&2
  exit 1
fi
FLATPAK_OWNED=0
cleanup_flatpak() {
  if [ "$FLATPAK_OWNED" -eq 1 ]; then
    FLATPAK_OWNED=0
    flatpak uninstall --user -y --noninteractive "$FLATPAK_ID"
  fi
}
flatpak install --user -y --noninteractive "$FLATPAK_FILE"
FLATPAK_OWNED=1
trap cleanup_flatpak EXIT
flatpak info --user "$FLATPAK_ID" >/dev/null
QT_QPA_PLATFORM=offscreen xvfb-run -a -s "-screen 0 1280x900x24" flatpak run "$FLATPAK_ID" --self-test
IMMICH_GO_GUI_HEADLESS=1 xvfb-run -a -s "-screen 0 1280x900x24" flatpak run \
  --filesystem="$SHOT_ABS_DIR" \
  "$FLATPAK_ID" --smoke-test-gui --smoke-screenshot "$SHOT_ABS_DIR/linux-flatpak.png"
test -s "$SHOT_ABS_DIR/linux-flatpak.png"
IMMICH_GO_GUI_HEADLESS=1 xvfb-run -a -s "-screen 0 1280x900x24" flatpak run \
  --env=LIBGL_ALWAYS_SOFTWARE=1 \
  "$FLATPAK_ID" --smoke-test-terminal
cleanup_flatpak
trap - EXIT

if ! command -v docker >/dev/null 2>&1; then
  echo "ERROR: docker is required to test .deb and .rpm installation in clean containers" >&2
  exit 1
fi

DEB_FILE="Immich-Go-GUI-$VERSION-Linux-x86_64.deb"
RPM_FILE="Immich-Go-GUI-$VERSION-Linux-x86_64.rpm"
CONTAINER_LOG_DIR="$(mktemp -d /tmp/immich-container-logs-XXXXXX)"
trap 'rm -rf "$CONTAINER_LOG_DIR"' EXIT

start_xvfb='
  Xvfb :99 -screen 0 1280x900x24 >/tmp/xvfb.log 2>&1 &
  XVFB_PID=$!
  trap "kill $XVFB_PID 2>/dev/null || true" EXIT
  for _ in $(seq 1 50); do
    if [ -S /tmp/.X11-unix/X99 ]; then break; fi
    if ! kill -0 "$XVFB_PID" 2>/dev/null; then
      cat /tmp/xvfb.log >&2 || true
      exit 1
    fi
    sleep 0.1
  done
'

apt_retry='
  apt_install_pkgs() {
    local attempt=1
    while true; do
      rm -rf /var/lib/apt/lists/*
      if apt-get update -qq -o Acquire::Retries=5 && \
         apt-get install -y -qq --no-install-recommends -o Acquire::Retries=5 "$@"; then
        return 0
      fi
      if [ "$attempt" -ge 3 ]; then
        echo "ERROR: apt-get install failed after $attempt attempts" >&2
        return 1
      fi
      echo "WARN: apt-get attempt $attempt failed (mirror sync?), retrying in 5s..." >&2
      attempt=$((attempt + 1))
      sleep 5
    done
  }
'

dnf_retry='
  dnf_install_pkgs() {
    local attempt=1
    while true; do
      if dnf install -y -q --setopt=retries=5 "$@"; then
        return 0
      fi
      if [ "$attempt" -ge 3 ]; then
        echo "ERROR: dnf install failed after $attempt attempts" >&2
        return 1
      fi
      echo "WARN: dnf install attempt $attempt failed, retrying in 5s..." >&2
      attempt=$((attempt + 1))
      dnf clean metadata -q || true
      sleep 5
    done
  }
'

echo "=== 4, 5 & 6. Launching clean Ubuntu 22.04 (AppImage), Ubuntu 24.04 (.deb) & Fedora 41 (.rpm) containers in parallel ==="
docker run --rm \
  -v "$PWD:/dist:ro" \
  -v "$SHOT_ABS_DIR:/shots" \
  -e APPIMAGE="$APPIMAGE" \
  -e START_XVFB="$start_xvfb" \
  -e APT_RETRY="$apt_retry" \
  ubuntu:22.04 \
  bash -euo pipefail -c '
    export DEBIAN_FRONTEND=noninteractive
    eval "$APT_RETRY"
    # Intentionally omit libxkbcommon-x11-0, libxcb-cursor0, and extra xcb-* packages
    # so the AppImage must supply them from AppDir/usr/lib (matching AppImageHub).
    apt_install_pkgs \
      xvfb libgl1 libegl1 libglib2.0-0 libdbus-1-3 libfontconfig1 libfreetype6 \
      libx11-6 libxcb1 libx11-xcb1 libxi6 libxrender1 libxext6 desktop-file-utils
    APPIMAGE_WORKDIR="$(mktemp -d /tmp/immich-appimage-XXXXXX)"
    trap "rm -rf $APPIMAGE_WORKDIR" EXIT
    cd "$APPIMAGE_WORKDIR"
    "/dist/$APPIMAGE" --appimage-extract >/dev/null
    test -x squashfs-root/AppRun
    test -e squashfs-root/.DirIcon
    test -f squashfs-root/usr/share/metainfo/io.github.shitan198u.immich-go-gui.appdata.xml
    test -f squashfs-root/usr/lib/libxkbcommon-x11.so.0
    test -f squashfs-root/usr/lib/libxcb-cursor.so.0
    desktop-file-validate squashfs-root/immich-go-gui.desktop
    export XDG_RUNTIME_DIR=/tmp/runtime-root
    mkdir -p "$XDG_RUNTIME_DIR" && chmod 700 "$XDG_RUNTIME_DIR"
    unset WAYLAND_DISPLAY
    QT_QPA_PLATFORM=offscreen ./squashfs-root/AppRun --self-test
    eval "$START_XVFB"
    DISPLAY=:99 IMMICH_GO_GUI_HEADLESS=1 ./squashfs-root/AppRun \
      --smoke-test-gui --smoke-screenshot /shots/linux-appimage-ubuntu22.png
    chmod a+r /shots/linux-appimage-ubuntu22.png
  ' >"$CONTAINER_LOG_DIR/appimage-ubuntu22.log" 2>&1 &
APPIMAGE_PID=$!

docker run --rm \
  -v "$PWD:/dist:ro" \
  -v "$SHOT_ABS_DIR:/shots" \
  -e DEB_FILE="$DEB_FILE" \
  -e START_XVFB="$start_xvfb" \
  -e APT_RETRY="$apt_retry" \
  ubuntu:24.04 \
  bash -euo pipefail -c '
    export DEBIAN_FRONTEND=noninteractive
    eval "$APT_RETRY"
    apt_install_pkgs \
      xvfb libxkbcommon-x11-0 libxcb-cursor0 libegl1 libgl1 \
      libxcb-xinerama0 libxcb-icccm4 libxcb-image0 libxcb-keysyms1 \
      libxcb-render-util0 libxcb-shape0 libx11-xcb1 libxext6 libxrender1 \
      libxi6 libglib2.0-0 libdbus-1-3 libfontconfig1 libfreetype6
    dpkg -i "/dist/$DEB_FILE"
    test -x /opt/immich-go-gui/Immich-Go-GUI
    test -f /usr/share/applications/immich-go-gui.desktop
    test -f /usr/share/metainfo/io.github.shitan198u.immich-go-gui.metainfo.xml
    export XDG_RUNTIME_DIR=/tmp/runtime-root
    mkdir -p "$XDG_RUNTIME_DIR" && chmod 700 "$XDG_RUNTIME_DIR"
    unset WAYLAND_DISPLAY
    QT_QPA_PLATFORM=offscreen /opt/immich-go-gui/Immich-Go-GUI --self-test
    eval "$START_XVFB"
    DISPLAY=:99 IMMICH_GO_GUI_HEADLESS=1 /opt/immich-go-gui/Immich-Go-GUI \
      --smoke-test-gui --smoke-screenshot /shots/linux-deb-ubuntu24.png
    chmod a+r /shots/linux-deb-ubuntu24.png
  ' >"$CONTAINER_LOG_DIR/ubuntu.log" 2>&1 &
UBUNTU_PID=$!

docker run --rm \
  -v "$PWD:/dist:ro" \
  -v "$SHOT_ABS_DIR:/shots" \
  -e RPM_FILE="$RPM_FILE" \
  -e START_XVFB="$start_xvfb" \
  -e DNF_RETRY="$dnf_retry" \
  fedora:41 \
  bash -euo pipefail -c '
    eval "$DNF_RETRY"
    dnf_install_pkgs \
      xorg-x11-server-Xvfb libxkbcommon-x11 xcb-util-cursor xcb-util-wm \
      xcb-util-image xcb-util-keysyms xcb-util-renderutil libxcb \
      libglvnd-egl libglvnd-glx libX11-xcb fontconfig freetype dbus-libs glib2
    dnf install -y -q "/dist/$RPM_FILE"
    test -x /opt/immich-go-gui/Immich-Go-GUI
    test -f /usr/share/applications/immich-go-gui.desktop
    test -f /usr/share/metainfo/io.github.shitan198u.immich-go-gui.metainfo.xml
    export XDG_RUNTIME_DIR=/tmp/runtime-root
    mkdir -p "$XDG_RUNTIME_DIR" && chmod 700 "$XDG_RUNTIME_DIR"
    unset WAYLAND_DISPLAY
    QT_QPA_PLATFORM=offscreen /opt/immich-go-gui/Immich-Go-GUI --self-test
    eval "$START_XVFB"
    DISPLAY=:99 IMMICH_GO_GUI_HEADLESS=1 /opt/immich-go-gui/Immich-Go-GUI \
      --smoke-test-gui --smoke-screenshot /shots/linux-rpm-fedora41.png
    chmod a+r /shots/linux-rpm-fedora41.png
  ' >"$CONTAINER_LOG_DIR/fedora.log" 2>&1 &
FEDORA_PID=$!

set +e
wait "$APPIMAGE_PID"
APPIMAGE_RC=$?
wait "$UBUNTU_PID"
UBUNTU_RC=$?
wait "$FEDORA_PID"
FEDORA_RC=$?
set -e

echo "--- Ubuntu 22.04 (AppImage) container log ---"
cat "$CONTAINER_LOG_DIR/appimage-ubuntu22.log"
echo "--- Ubuntu 24.04 (.deb) container log ---"
cat "$CONTAINER_LOG_DIR/ubuntu.log"
echo "--- Fedora 41 (.rpm) container log ---"
cat "$CONTAINER_LOG_DIR/fedora.log"

[ "$APPIMAGE_RC" -eq 0 ] || { echo "ERROR: Ubuntu 22.04 AppImage container test failed (exit $APPIMAGE_RC)" >&2; exit "$APPIMAGE_RC"; }
[ "$UBUNTU_RC" -eq 0 ] || { echo "ERROR: Ubuntu 24.04 .deb container test failed (exit $UBUNTU_RC)" >&2; exit "$UBUNTU_RC"; }
[ "$FEDORA_RC" -eq 0 ] || { echo "ERROR: Fedora 41 .rpm container test failed (exit $FEDORA_RC)" >&2; exit "$FEDORA_RC"; }
test -s "$SHOT_ABS_DIR/linux-appimage-ubuntu22.png"
test -s "$SHOT_ABS_DIR/linux-deb-ubuntu24.png"
test -s "$SHOT_ABS_DIR/linux-rpm-fedora41.png"

echo "All Linux standalone & packaged deliverable checks passed!"
