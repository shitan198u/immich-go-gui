#!/usr/bin/env bash
# Provision a disposable local Immich instance in Docker and create an admin API key.
# Adapted from simulot/immich-go's scripts/e2e/e2e-provision.sh for immich-go-gui E2E tests.
# Credentials are written with mode 0600 and never printed to stdout.

set -euo pipefail

E2E_PROJECT="${E2E_PROJECT:-immich-gui-e2e}"
E2E_DEFAULT_ROOT="${XDG_CACHE_HOME:-$HOME/.cache}"
E2E_INSTALL_DIR="${E2E_INSTALL_DIR-${E2E_DEFAULT_ROOT}/immich-gui-e2e-server}"
E2E_PORT="${E2E_PORT:-2283}"
IMMICH_VERSION="${IMMICH_VERSION:-release}"
E2E_ADMIN_EMAIL="${E2E_ADMIN_EMAIL:-e2e-admin@example.com}"
E2E_ADMIN_PASSWORD="${E2E_ADMIN_PASSWORD:-E2eTestPassword123!}"
E2E_ADMIN_NAME="${E2E_ADMIN_NAME:-E2E Admin}"
OUTPUT_FILE="${OUTPUT_FILE:-${E2E_INSTALL_DIR}/e2eusers.env}"

usage() {
  cat <<'EOF'
Usage: provision_immich.sh [--cleanup]

Environment:
  E2E_PROJECT         Docker Compose project name (default: immich-gui-e2e)
  E2E_INSTALL_DIR     Directory for compose files and data (default: ${XDG_CACHE_HOME:-$HOME/.cache}/immich-gui-e2e-server)
  E2E_PORT            Loopback port for Immich API (default: 2283)
  IMMICH_VERSION      Immich release tag or 'release' (default: release)
  OUTPUT_FILE         Credentials env file path (default: <E2E_INSTALL_DIR>/e2eusers.env)
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

compose() {
  docker compose \
    --project-name "$E2E_PROJECT" \
    -f "$E2E_INSTALL_DIR/docker-compose.yml" \
    -f "$E2E_INSTALL_DIR/docker-compose.e2e.yml" \
    --env-file "$E2E_INSTALL_DIR/.env" \
    "$@"
}

validate_cleanup_install_dir() {
  local dir="$1"
  if [[ -z "$dir" ]]; then
    echo "ERROR: E2E_INSTALL_DIR must not be empty" >&2
    exit 1
  fi
  local trimmed="$dir"
  while [[ "$trimmed" == */ ]]; do
    trimmed="${trimmed%/}"
  done
  if [[ -z "$trimmed" ]]; then
    echo "ERROR: refusing to remove unsafe E2E_INSTALL_DIR: $dir" >&2
    exit 1
  fi
  if [[ -L "$trimmed" ]]; then
    echo "ERROR: E2E_INSTALL_DIR must not be a symlink: $dir" >&2
    exit 1
  fi
  if [[ ! -e "$trimmed" ]]; then
    CLEANUP_DIR=""
    return 0
  fi
  python3 - "$trimmed" <<'PY' || exit 1
import os
import stat
import sys

path = sys.argv[1]
norm = os.path.normpath(path)
if norm in ("/", ".", ".."):
    raise SystemExit(f"ERROR: refusing to remove unsafe E2E_INSTALL_DIR: {path}")
st = os.lstat(path)
if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
    raise SystemExit(
        f"ERROR: invalid E2E_INSTALL_DIR (must be a non-symlink directory): {path}"
    )
real = os.path.realpath(path)
home = os.path.realpath(os.path.expanduser("~"))
if real == "/" or real == home:
    raise SystemExit(f"ERROR: refusing to remove unsafe E2E_INSTALL_DIR: {path}")
if st.st_uid != os.getuid():
    raise SystemExit(
        f"ERROR: E2E_INSTALL_DIR {path} is owned by uid {st.st_uid}, expected {os.getuid()}"
    )
PY
  CLEANUP_DIR="$trimmed"
}

if [[ "${1:-}" == "--cleanup" ]]; then
  CLEANUP_DIR=""
  validate_cleanup_install_dir "$E2E_INSTALL_DIR"
  if [[ -n "$CLEANUP_DIR" ]]; then
    if [[ -f "$CLEANUP_DIR/docker-compose.yml" && -f "$CLEANUP_DIR/docker-compose.e2e.yml" ]]; then
      if ! compose down --volumes --remove-orphans; then
        echo "ERROR: docker compose teardown failed; keeping manifests in $CLEANUP_DIR for retry" >&2
        exit 1
      fi
    fi
    if ! rm -rf "$CLEANUP_DIR" 2>/dev/null; then
      sudo rm -rf "$CLEANUP_DIR" || {
        echo "ERROR: failed to remove $CLEANUP_DIR" >&2
        exit 1
      }
    fi
  fi
  echo "Cleaned up E2E Immich instance in $E2E_INSTALL_DIR"
  exit 0
fi

for cmd in docker curl python3; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "ERROR: required command '$cmd' not found" >&2
    exit 1
  fi
done

ensure_private_install_dir() {
  local dir="$1"
  if [[ -L "$dir" ]]; then
    echo "ERROR: E2E_INSTALL_DIR must not be a symlink: $dir" >&2
    exit 1
  fi
  if [[ -e "$dir" ]]; then
    if [[ ! -d "$dir" ]]; then
      echo "ERROR: E2E_INSTALL_DIR exists and is not a directory: $dir" >&2
      exit 1
    fi
  else
    mkdir -p -m 700 "$dir"
  fi
  python3 - "$dir" <<'PY'
import os
import stat
import sys

path = sys.argv[1]
st = os.lstat(path)
if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
    raise SystemExit(f"ERROR: invalid E2E_INSTALL_DIR: {path}")
if st.st_uid != os.getuid():
    raise SystemExit(
        f"ERROR: E2E_INSTALL_DIR {path} is owned by uid {st.st_uid}, expected {os.getuid()}"
    )
os.chmod(path, 0o700)
PY
}

ensure_private_install_dir "$E2E_INSTALL_DIR"
mkdir -p \
  "$E2E_INSTALL_DIR/library" \
  "$E2E_INSTALL_DIR/postgres" \
  "$E2E_INSTALL_DIR/ml-model-cache" \
  "$E2E_INSTALL_DIR/redis"

if [[ "$IMMICH_VERSION" == "latest" || "$IMMICH_VERSION" == "release" ]]; then
  BASE_URL="https://github.com/immich-app/immich/releases/latest/download"
else
  BASE_URL="https://github.com/immich-app/immich/releases/download/${IMMICH_VERSION}"
fi

echo "Downloading Immich ($IMMICH_VERSION) compose files to $E2E_INSTALL_DIR..."
curl --retry 5 --retry-delay 2 --retry-all-errors -fsSL "${BASE_URL}/docker-compose.yml" -o "$E2E_INSTALL_DIR/docker-compose.yml"
curl --retry 5 --retry-delay 2 --retry-all-errors -fsSL "${BASE_URL}/example.env" -o "$E2E_INSTALL_DIR/.env"

if [[ "$IMMICH_VERSION" != "latest" && "$IMMICH_VERSION" != "release" ]]; then
  if grep -q '^IMMICH_VERSION=' "$E2E_INSTALL_DIR/.env"; then
    sed -i.bak -E "s|^IMMICH_VERSION=.*|IMMICH_VERSION=${IMMICH_VERSION}|" "$E2E_INSTALL_DIR/.env"
    rm -f "$E2E_INSTALL_DIR/.env.bak"
  else
    printf '\nIMMICH_VERSION=%s\n' "$IMMICH_VERSION" >>"$E2E_INSTALL_DIR/.env"
  fi
else
  # Let example.env's IMMICH_VERSION (typically 'release') take effect
  unset IMMICH_VERSION
fi

# Override paths to stay self-contained in E2E_INSTALL_DIR and bind API to loopback only.
if grep -q '^UPLOAD_LOCATION=' "$E2E_INSTALL_DIR/.env"; then
  sed -i.bak -E "s|^UPLOAD_LOCATION=.*|UPLOAD_LOCATION=${E2E_INSTALL_DIR}/library|" "$E2E_INSTALL_DIR/.env"
  rm -f "$E2E_INSTALL_DIR/.env.bak"
fi
if grep -q '^DB_DATA_LOCATION=' "$E2E_INSTALL_DIR/.env"; then
  sed -i.bak -E "s|^DB_DATA_LOCATION=.*|DB_DATA_LOCATION=${E2E_INSTALL_DIR}/postgres|" "$E2E_INSTALL_DIR/.env"
  rm -f "$E2E_INSTALL_DIR/.env.bak"
fi

cat <<EOF >"$E2E_INSTALL_DIR/docker-compose.e2e.yml"
services:
  immich-server:
    container_name: ${E2E_PROJECT}_server
    ports: !override
      - "127.0.0.1:${E2E_PORT}:2283"
  immich-machine-learning:
    container_name: ${E2E_PROJECT}_machine_learning
    volumes: !override
      - ./ml-model-cache:/cache
  redis:
    container_name: ${E2E_PROJECT}_redis
  database:
    container_name: ${E2E_PROJECT}_postgres
EOF

GHCR_LOGGED_IN=false

cleanup_ghcr_login() {
  if [[ "$GHCR_LOGGED_IN" == "true" ]]; then
    docker logout ghcr.io >/dev/null 2>&1 || true
    GHCR_LOGGED_IN=false
  fi
}

maybe_login_ghcr() {
  local token="${GHCR_TOKEN:-}"
  local actor="${GHCR_ACTOR:-${GITHUB_ACTOR:-x-access-token}}"
  if [[ -z "$token" ]]; then
    return 0
  fi
  trap cleanup_ghcr_login EXIT
  if printf '%s\n' "$token" | docker login ghcr.io -u "$actor" --password-stdin >/dev/null 2>&1; then
    GHCR_LOGGED_IN=true
    echo "Authenticated to ghcr.io for image pulls."
  else
    echo "WARNING: docker login to ghcr.io failed; continuing with anonymous pulls." >&2
  fi
}

pull_service_with_retry() {
  local service="$1"
  local max_attempts="${E2E_PULL_ATTEMPTS:-5}"
  local delay=5
  local attempt=1
  local pull_output=""

  while ((attempt <= max_attempts)); do
    if pull_output="$(compose pull -q "$service" 2>&1)"; then
      echo "Pulled image for service '$service'."
      return 0
    fi

    printf '%s\n' "$pull_output" >&2
    if [[ "$GHCR_LOGGED_IN" == "true" ]] && grep -qiE 'unauthorized|denied|authentication required|403 forbidden' <<<"$pull_output"; then
      echo "WARNING: authenticated pull failed for '$service'; falling back to anonymous pull." >&2
      cleanup_ghcr_login
    fi

    if ((attempt == max_attempts)); then
      echo "ERROR: failed to pull service '$service' after ${max_attempts} attempts" >&2
      return 1
    fi

    echo "Pull for '$service' failed (attempt ${attempt}/${max_attempts}); retrying in ${delay}s..." >&2
    sleep "$delay"
    delay=$((delay * 2))
    attempt=$((attempt + 1))
  done
}

pull_images_with_retry() {
  local services_raw=""
  local -a services=()
  local line=""
  if services_raw="$(compose config --services 2>/dev/null)" && [[ -n "$services_raw" ]]; then
    while IFS= read -r line; do
      [[ -n "$line" ]] && services+=("$line")
    done <<<"$services_raw"
  fi
  if ((${#services[@]} == 0)); then
    services=(database redis immich-machine-learning immich-server)
  fi

  local service
  for service in "${services[@]}"; do
    pull_service_with_retry "$service"
  done
}

echo "Pulling Immich Docker images..."
maybe_login_ghcr
pull_images_with_retry
cleanup_ghcr_login

echo "Starting Immich stack on http://127.0.0.1:${E2E_PORT}..."
compose up -d --force-recreate --remove-orphans

IMMICH_URL="http://127.0.0.1:${E2E_PORT}"
echo "Waiting for Immich API at ${IMMICH_URL}..."
ready=false
deadline=$((SECONDS + 300))
while ((SECONDS < deadline)); do
  if curl -sf --connect-timeout 2 --max-time 5 "${IMMICH_URL}/api/server/ping" >/dev/null 2>&1; then
    ready=true
    break
  fi
  sleep 2
done

if [[ "$ready" != "true" ]]; then
  compose ps >&2 || true
  compose logs --tail=80 immich-server >&2 || true
  echo "ERROR: Immich API did not become ready within 300s" >&2
  exit 1
fi

echo "Provisioning E2E admin user and API key..."
mkdir -p "$(dirname "$OUTPUT_FILE")"
umask 077
tmp_env="$(mktemp "${OUTPUT_FILE}.XXXXXX")"

if ! IMMICH_URL="$IMMICH_URL" \
  E2E_ADMIN_EMAIL="$E2E_ADMIN_EMAIL" \
  E2E_ADMIN_PASSWORD="$E2E_ADMIN_PASSWORD" \
  E2E_ADMIN_NAME="$E2E_ADMIN_NAME" \
  python3 - <<'PY' >"$tmp_env"; then
import json
import os
import sys
import urllib.error
import urllib.request

base = os.environ["IMMICH_URL"].rstrip("/")
email = os.environ["E2E_ADMIN_EMAIL"]
password = os.environ["E2E_ADMIN_PASSWORD"]
name = os.environ["E2E_ADMIN_NAME"]


def post(path: str, payload: dict, token: str | None = None) -> dict:
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        f"{base}{path}",
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


try:
    post(
        "/api/auth/admin-sign-up",
        {"email": email, "password": password, "name": name},
    )
except urllib.error.HTTPError as exc:
    if exc.code not in (400, 403, 409):
        print(f"admin-sign-up failed: HTTP {exc.code}", file=sys.stderr)
        sys.exit(1)

login_res = post("/api/auth/login", {"email": email, "password": password})
access_token = login_res.get("accessToken")
if not access_token:
    print("login did not return accessToken", file=sys.stderr)
    sys.exit(1)

key_res = post(
    "/api/api-keys",
    {"name": "immich-go-gui-e2e", "permissions": ["all"]},
    token=access_token,
)
api_key = key_res.get("secret")
if not api_key:
    print("api-keys did not return secret", file=sys.stderr)
    sys.exit(1)

print(f"IMMICH_E2E_URL={base}")
print(f"IMMICH_E2E_API_KEY={api_key}")
PY
  rm -f "$tmp_env"
  echo "ERROR: failed to provision Immich E2E user/API key" >&2
  exit 1
fi

chmod 600 "$tmp_env"
mv "$tmp_env" "$OUTPUT_FILE"
echo "Immich E2E server ready at ${IMMICH_URL} (credentials written to ${OUTPUT_FILE}, mode 0600)"
