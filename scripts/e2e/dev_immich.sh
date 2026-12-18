#!/usr/bin/env bash
# Isolated local Immich development and manual GUI testing harness.
# Wraps scripts/e2e/provision_immich.sh on a dedicated Docker project/port
# with seeded sample media and an isolated XDG_CONFIG_HOME profile.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
PROVISION_SCRIPT="$SCRIPT_DIR/provision_immich.sh"

DEV_PROJECT="${DEV_PROJECT:-immich-gui-dev}"
DEV_PORT="${DEV_PORT:-22840}"
CACHE_ROOT="${XDG_CACHE_HOME:-$HOME/.cache}"
DEV_DIR="${DEV_DIR:-${CACHE_ROOT}/immich-gui-dev-server}"
DEV_ENV_FILE="${DEV_DIR}/e2eusers.env"
DEV_MEDIA_DIR="${DEV_DIR}/sample-media"
DEV_CONFIG_HOME="${DEV_DIR}/xdg-config"

usage() {
  cat <<'EOF'
Usage: dev_immich.sh <up|down|reset|status|seed|gui|e2e> [extra args...]

Commands:
  up       Start isolated Docker Immich server, seed sample media, and prepare dev-test GUI profile
  status   Show container status, Immich ping status, seeded media count, and isolated config path
  seed     (Re)generate sample PNG images in the isolated sample-media folder
  gui      Launch Immich-Go GUI using isolated XDG_CONFIG_HOME pre-wired to the dev Immich server
  e2e      Run app.py --smoke-test-e2e against the running isolated dev Immich server
  reset    Tear down volumes/data cleanly and re-provision a fresh Immich instance
  down     Tear down the dev Immich containers, volumes, and isolated server directory

Environment overrides:
  DEV_PROJECT   Docker Compose project name (default: immich-gui-dev)
  DEV_PORT      Loopback port (default: 22840)
  DEV_DIR       Isolated cache/state root (default: ${XDG_CACHE_HOME:-$HOME/.cache}/immich-gui-dev-server)
  IMMICH_VERSION Immich tag or 'release' (default: release)
EOF
}

seed_sample_media() {
  mkdir -p "$DEV_MEDIA_DIR"
  python3 - "$DEV_MEDIA_DIR" <<'PY'
import struct
import sys
import zlib
from pathlib import Path

dest = Path(sys.argv[1])
samples = [
    ("sample_01.png", (32, 144, 208)),
    ("sample_02.png", (79, 179, 164)),
    ("sample_03.png", (225, 81, 46)),
]


def chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", crc)


for filename, rgb in samples:
    w, h = 16, 16
    row = b"\x00" + bytes(rgb) * w
    raw = row * h
    ihdr = struct.pack("!IIBBBBB", w, h, 8, 2, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )
    (dest / filename).write_bytes(png)
PY
  echo "Seeded 3 sample images in $DEV_MEDIA_DIR"
}

write_isolated_gui_profile() {
  if [[ ! -f "$DEV_ENV_FILE" ]]; then
    echo "ERROR: $DEV_ENV_FILE not found; run 'dev_immich.sh up' first." >&2
    exit 1
  fi
  local immich_url=""
  local immich_key=""
  while IFS='=' read -r k v; do
    case "$k" in
      IMMICH_E2E_URL) immich_url="$v" ;;
      IMMICH_E2E_API_KEY) immich_key="$v" ;;
    esac
  done <"$DEV_ENV_FILE"

  if [[ -z "$immich_url" || -z "$immich_key" ]]; then
    echo "ERROR: missing credentials in $DEV_ENV_FILE" >&2
    exit 1
  fi

  local app_cfg="$DEV_CONFIG_HOME/immich-go-gui"
  local prof_dir="$app_cfg/profiles/dev-test"
  mkdir -p -m 700 "$app_cfg" "$prof_dir"

  cat >"$app_cfg/profiles.toml" <<'EOF'
schema_version = 1
active_profile = "dev-test"

[[profiles]]
name = "dev-test"
created_at = "2026-01-01T00:00:00+00:00"
EOF
  chmod 600 "$app_cfg/profiles.toml"

  cat >"$prof_dir/config.toml" <<EOF
schema_version = 3

[general]
theme = "system"
advanced_mode = false
allow_untested_updates = false

[server]
url = "${immich_url}"
skip_ssl = false
client_timeout_minutes = 60

[secrets]
provider = "config"
EOF
  chmod 644 "$prof_dir/config.toml"

  umask 077
  printf 'api_key = "%s"\n' "$immich_key" >"$prof_dir/secrets.toml"
  chmod 600 "$prof_dir/secrets.toml"
}

cleanup_dev_dir() {
  if [[ -f "$DEV_DIR/docker-compose.yml" && -f "$DEV_DIR/docker-compose.e2e.yml" ]]; then
    docker compose \
      --project-name "$DEV_PROJECT" \
      -f "$DEV_DIR/docker-compose.yml" \
      -f "$DEV_DIR/docker-compose.e2e.yml" \
      --env-file "$DEV_DIR/.env" \
      down --volumes --remove-orphans || true
  fi
  # Postgres/Redis containers write root-owned files under bind mounts; remove
  # those subdirectories inside a one-shot container so local teardown never blocks on sudo.
  if [[ -d "$DEV_DIR" ]]; then
    local helper_img=""
    helper_img="$(docker images --format '{{.Repository}}:{{.Tag}}' | grep -E 'redis|postgres|immich' | head -n 1 || true)"
    if [[ -n "$helper_img" ]]; then
      docker run --rm -v "$DEV_DIR:/cleanup" --entrypoint sh "$helper_img" \
        -c 'rm -rf /cleanup/postgres /cleanup/library /cleanup/redis /cleanup/ml-model-cache' >/dev/null 2>&1 || true
    fi
  fi
  E2E_PROJECT="$DEV_PROJECT" \
    E2E_INSTALL_DIR="$DEV_DIR" \
    bash "$PROVISION_SCRIPT" --cleanup
}

cmd="${1:-help}"
if [[ $# -gt 0 ]]; then
  shift
fi

case "$cmd" in
  up)
    E2E_PROJECT="$DEV_PROJECT" \
      E2E_PORT="$DEV_PORT" \
      E2E_INSTALL_DIR="$DEV_DIR" \
      OUTPUT_FILE="$DEV_ENV_FILE" \
      bash "$PROVISION_SCRIPT"
    seed_sample_media
    write_isolated_gui_profile
    echo "Dev Immich ready:"
    echo "  Server URL : http://127.0.0.1:${DEV_PORT}"
    echo "  Media dir  : ${DEV_MEDIA_DIR}"
    echo "  GUI config : ${DEV_CONFIG_HOME}/immich-go-gui (profile: dev-test)"
    echo "Launch isolated GUI with: bash scripts/e2e/dev_immich.sh gui"
    ;;
  seed)
    seed_sample_media
    ;;
  status)
    echo "Dev Immich URL : http://127.0.0.1:${DEV_PORT}"
    echo "Install dir    : ${DEV_DIR}"
    echo "Sample media   : ${DEV_MEDIA_DIR} ($(find "$DEV_MEDIA_DIR" -maxdepth 1 -type f 2>/dev/null | wc -l) files)"
    echo "GUI XDG config : ${DEV_CONFIG_HOME}"
    if curl -sf --connect-timeout 2 --max-time 4 "http://127.0.0.1:${DEV_PORT}/api/server/ping" >/dev/null 2>&1; then
      echo "API health     : reachable"
    else
      echo "API health     : not reachable"
    fi
    if [[ -f "$DEV_DIR/docker-compose.yml" && -f "$DEV_DIR/docker-compose.e2e.yml" ]]; then
      docker compose \
        --project-name "$DEV_PROJECT" \
        -f "$DEV_DIR/docker-compose.yml" \
        -f "$DEV_DIR/docker-compose.e2e.yml" \
        --env-file "$DEV_DIR/.env" \
        ps || true
    fi
    ;;
  gui)
    if [[ ! -f "$DEV_ENV_FILE" ]]; then
      echo "ERROR: Dev Immich is not provisioned yet. Run 'bash scripts/e2e/dev_immich.sh up' first." >&2
      exit 1
    fi
    write_isolated_gui_profile
    unset IMMICH_GO_GUI_CONFIG
    export IMMICH_GO_GUI_NO_KEYRING=1
    export XDG_CONFIG_HOME="$DEV_CONFIG_HOME"
    export XDG_DATA_HOME="${DEV_DIR}/xdg-data"
    export IMMICH_GO_GUI_SETTINGS_PATH="$DEV_CONFIG_HOME/immich-go-gui/settings.ini"
    cd "$REPO_ROOT"
    exec uv run python app.py "$@"
    ;;
  e2e)
    if [[ ! -f "$DEV_ENV_FILE" ]]; then
      echo "ERROR: Dev Immich is not provisioned yet. Run 'bash scripts/e2e/dev_immich.sh up' first." >&2
      exit 1
    fi
    set -a
    # shellcheck source=/dev/null
    . "$DEV_ENV_FILE"
    set +a
    unset IMMICH_GO_GUI_CONFIG
    export IMMICH_GO_GUI_NO_KEYRING=1
    export IMMICH_E2E_MEDIA_DIR="$DEV_MEDIA_DIR"
    export XDG_CONFIG_HOME="$DEV_CONFIG_HOME"
    export XDG_DATA_HOME="${DEV_DIR}/xdg-data"
    cd "$REPO_ROOT"
    exec uv run python app.py --smoke-test-e2e "$@"
    ;;
  down)
    cleanup_dev_dir
    ;;
  reset)
    cleanup_dev_dir
    E2E_PROJECT="$DEV_PROJECT" \
      E2E_PORT="$DEV_PORT" \
      E2E_INSTALL_DIR="$DEV_DIR" \
      OUTPUT_FILE="$DEV_ENV_FILE" \
      bash "$PROVISION_SCRIPT"
    seed_sample_media
    write_isolated_gui_profile
    ;;
  -h|--help|help)
    usage
    ;;
  *)
    echo "Unknown command: $cmd" >&2
    usage >&2
    exit 1
    ;;
esac
