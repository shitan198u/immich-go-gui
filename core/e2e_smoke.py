"""Real-binary, real-server end-to-end smoke verification helpers.

Pure Python module (Qt-free) used by ``app.py --smoke-test-e2e`` and pytest.
"""

from __future__ import annotations

import os
import shutil
import struct
import subprocess
import tempfile
import time
import zlib
from pathlib import Path

from core.binary_manager import (
    RECOMMENDED_IMMICH_GO_VERSION,
    BinaryManager,
    clean_version,
    parse_version_output,
    scrub_sensitive_env,
)
from core.cli_schema import TAB_COMMANDS
from core.command_builder import (
    CommandPlan,
    build_plan_from_state,
    mask_command_for_display,
)
from core.config_manager import (
    SecretStore,
    default_config_path,
    get_secret_with_fallback,
    load_config,
    save_secret_with_fallback,
    save_server_url,
)
from core.models import RunRecord, RunStatus
from core.network import normalize_server_url, test_immich_connection
from core.profile_manager import profile_dir
from core.run_engine import (
    RunController,
    extract_secret_env_values,
    prepare_pty_environment,
    redact_secrets,
)
from core.run_history import history_file_path


def create_sample_png(dest_dir: Path, filename: str = "e2e_sample.png") -> Path:
    """Create a minimal valid 8x8 RGB PNG file using only the Python stdlib.

    Uses fresh random RGB pixels per call so sequential E2E runs against a
    shared Immich server are not silently deduplicated by asset checksum.
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    width, height = 8, 8
    raw_rows = b"".join(b"\x00" + os.urandom(width * 3) for _ in range(height))

    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", crc)

    ihdr = struct.pack("!IIBBBBB", width, height, 8, 2, 0, 0, 0)
    png_bytes = (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(raw_rows))
        + _chunk(b"IEND", b"")
    )
    target = dest_dir / filename
    target.write_bytes(png_bytes)
    return target


def execute_plan_via_pty_env(
    plan: CommandPlan,
    timeout: float = 120.0,
) -> tuple[int, str, str]:
    """Execute a CommandPlan using direct in-memory scrubbed environment injection."""
    if not plan.binary_path or not plan.argv:
        raise RuntimeError("CommandPlan has empty binary_path or argv")

    full_cmd = [plan.binary_path, *plan.argv]
    proc = subprocess.run(
        full_cmd,
        env=prepare_pty_environment(plan.env),
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=timeout,
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


def execute_plan_via_run_controller(
    plan: CommandPlan,
    *,
    profile_name: str,
    timeout: float = 120.0,
) -> tuple[RunRecord, str]:
    """Execute a CommandPlan through RunController and the embedded alacritty_pty PTY."""
    if not plan.binary_path or not plan.argv:
        raise RuntimeError("CommandPlan has empty binary_path or argv")

    controller = RunController.start(
        plan,
        profile_name=profile_name,
        cols=100,
        rows=30,
    )
    try:
        deadline = time.monotonic() + timeout
        record: RunRecord | None = None
        while time.monotonic() < deadline:
            record = controller.poll()
            if record is not None:
                break
            time.sleep(0.05)
        if record is None:
            raise RuntimeError(f"RunController PTY run timed out after {timeout}s")
    finally:
        if not controller.finished:
            try:
                controller.cancel(grace_ms=500)
            except Exception:
                pass

    log_path = Path(record.log_path) if record.log_path else None
    if log_path is None or not log_path.is_file():
        raise RuntimeError(
            f"RunController PTY run did not write transcript log: {record.log_path!r}"
        )
    log_text = log_path.read_text(encoding="utf-8", errors="replace")

    if record.status != RunStatus.SUCCEEDED or record.exit_code != 0:
        masked = " ".join(mask_command_for_display([plan.binary_path, *plan.argv]))
        safe_log = redact_secrets(log_text, extract_secret_env_values(plan.env))
        raise RuntimeError(
            f"RunController PTY run failed (status={record.status.value}, "
            f"exit_code={record.exit_code})\n"
            f"Command: {masked}\n"
            f"LOG:\n{safe_log}"
        )
    return record, log_text


def verify_immich_has_assets(
    server_url: str, api_key: str, timeout: float = 10.0
) -> int:
    """Count total assets on the real Immich server across all search pages."""
    import requests

    clean_url = normalize_server_url(server_url)
    headers = {"x-api-key": api_key, "Accept": "application/json"}

    total_count = 0
    page = 1
    page_size = 100
    last_search_status: int | None = None
    while page <= 100:
        resp = requests.post(
            f"{clean_url}/api/search/metadata",
            json={"page": page, "size": page_size},
            headers=headers,
            timeout=timeout,
        )
        last_search_status = resp.status_code
        if resp.status_code != 200:
            break
        data = resp.json()
        assets = data.get("assets", {}) if isinstance(data, dict) else {}
        items = assets.get("items", []) if isinstance(assets, dict) else []
        if not isinstance(items, list):
            break
        total_count += len(items)
        next_page = assets.get("nextPage") if isinstance(assets, dict) else None
        if not next_page or len(items) < page_size:
            return total_count
        page += 1
    else:
        return total_count

    stats_resp = requests.get(
        f"{clean_url}/api/server/statistics",
        headers=headers,
        timeout=timeout,
    )
    if stats_resp.status_code == 200:
        stats = stats_resp.json()
        if isinstance(stats, dict):
            return int(stats.get("photos", 0)) + int(stats.get("videos", 0))

    raise RuntimeError(
        f"Failed to verify uploaded assets on Immich server "
        f"(search HTTP {last_search_status}, stats HTTP {stats_resp.status_code})"
    )


def _build_checked_plan(
    name: str,
    tab_key: str,
    config_state: dict,
    tab_state: dict,
    binary_path: str,
    api_key: str,
    dry_run: bool = False,
    advanced_state: dict | None = None,
) -> tuple[CommandPlan, str]:
    plan = build_plan_from_state(
        tab_key=tab_key,
        config_state=config_state,
        tab_state=tab_state,
        binary_path=binary_path,
        dry_run=dry_run,
        advanced_state=advanced_state,
    )
    if plan.errors:
        raise RuntimeError(f"E2E scenario '{name}' plan errors: {plan.errors}")

    # Upload commands start an interactive Bubbletea TUI unless --no-ui precedes
    # positional paths; headless smoke checks must pass --no-ui.
    if tab_key.startswith("upload-") and "--no-ui" not in plan.argv:
        cmd_count = len(TAB_COMMANDS.get(tab_key, ()))
        plan.argv.insert(cmd_count, "--no-ui")

    if api_key and any(api_key in arg for arg in plan.argv):
        raise RuntimeError(f"E2E scenario '{name}' leaked API key into argv")

    masked_parts = mask_command_for_display([plan.binary_path, *plan.argv])
    masked = " ".join(masked_parts)
    if api_key and any(api_key in part for part in masked_parts):
        raise RuntimeError(f"E2E scenario '{name}' leaked API key in masked command")
    return plan, masked


def _run_checked_scenario(
    name: str,
    tab_key: str,
    config_state: dict,
    tab_state: dict,
    binary_path: str,
    api_key: str,
    dry_run: bool = False,
    advanced_state: dict | None = None,
) -> tuple[str, str]:
    plan, masked = _build_checked_plan(
        name=name,
        tab_key=tab_key,
        config_state=config_state,
        tab_state=tab_state,
        binary_path=binary_path,
        api_key=api_key,
        dry_run=dry_run,
        advanced_state=advanced_state,
    )

    code, stdout, stderr = execute_plan_via_pty_env(plan)
    if code != 0:
        raise RuntimeError(
            f"E2E scenario '{name}' failed with exit code {code}\n"
            f"Command: {masked}\n"
            f"STDOUT:\n{stdout}\n"
            f"STDERR:\n{stderr}"
        )
    return stdout, stderr


def ensure_real_immich_go(dest_dir: Path, version: str | None = None) -> Path:
    """Download, SHA256-verify, and extract a real immich-go binary using BinaryManager."""
    target_ver = clean_version(version or RECOMMENDED_IMMICH_GO_VERSION)
    if not target_ver:
        raise RuntimeError(f"Invalid immich-go version: {version!r}")
    bm = BinaryManager(base_dir=str(dest_dir))
    ok, msg = bm.download_and_install(target_ver)
    if not ok:
        raise RuntimeError(f"Failed to install immich-go v{target_ver}: {msg}")
    resolved = bm.resolve_binary_path()
    if not resolved or not Path(resolved).is_file():
        raise RuntimeError(
            f"immich-go v{target_ver} installed but binary not found at {resolved!r}"
        )
    return Path(resolved)


def run_real_e2e_smoke(
    server_url: str,
    api_key: str,
    binary_path: str | None = None,
    media_dir: Path | None = None,
    immich_go_version: str | None = None,
) -> None:
    """Run end-to-end checks against a real immich-go binary and real Immich server."""
    clean_url = normalize_server_url(server_url)
    if not clean_url:
        raise RuntimeError("IMMICH_E2E_URL is required")
    if not api_key:
        raise RuntimeError("IMMICH_E2E_API_KEY is required")

    temp_bin_dir: Path | None = None
    if binary_path:
        if not Path(binary_path).is_file():
            raise RuntimeError(f"immich-go binary not found at: {binary_path}")
        resolved_binary = binary_path
    else:
        temp_bin_dir = Path(tempfile.mkdtemp(prefix="immich-e2e-bin-"))
        try:
            resolved_binary = str(
                ensure_real_immich_go(temp_bin_dir, version=immich_go_version)
            )
        except Exception:
            shutil.rmtree(temp_bin_dir, ignore_errors=True)
            raise

    created_temp_media = False
    e2e_profile = f"immich-e2e-smoke-{os.getpid()}"
    e2e_secrets_path: Path | None = None
    e2e_profile_dir: Path | None = None
    profile_dir_existed = True
    try:
        # 1. Verify real immich-go binary responds to `version`
        ver_proc = subprocess.run(
            [resolved_binary, "version"],
            env=scrub_sensitive_env(),
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=30,
            check=False,
        )
        if ver_proc.returncode != 0:
            raise RuntimeError(
                f"immich-go version failed (exit {ver_proc.returncode}): "
                f"{ver_proc.stdout} {ver_proc.stderr}"
            )
        parsed_ver = parse_version_output(ver_proc.stdout or ver_proc.stderr)
        if not parsed_ver:
            raise RuntimeError(
                f"Could not parse immich-go version from output: {ver_proc.stdout!r}"
            )

        # 2. Live Immich connection preflight (valid key + invalid key)
        ok_res = test_immich_connection(clean_url, api_key, allow_local=True)
        if not ok_res.ok or ok_res.status_code != 200:
            raise RuntimeError(
                f"Connection preflight failed: {ok_res.message} (status={ok_res.status_code})"
            )

        bad_res = test_immich_connection(
            clean_url, "invalid-e2e-api-key", allow_local=True
        )
        if bad_res.ok or bad_res.status_code not in (401, 403):
            raise RuntimeError(
                f"Expected 401/403 for invalid API key, got ok={bad_res.ok} "
                f"status={bad_res.status_code}"
            )

        # 3. Config & secret persistence roundtrip in isolated config dir & profile
        save_server_url(clean_url)
        cfg = load_config()
        e2e_secrets_path = default_config_path().parent / f"{e2e_profile}.secrets.toml"
        save_secret_with_fallback(
            profile_name=e2e_profile,
            key="api_key",
            value=api_key,
            provider=cfg.secrets_provider,
            secrets_path=e2e_secrets_path,
        )
        reloaded = load_config()
        if reloaded.server_url != clean_url:
            raise RuntimeError(
                f"Config server_url roundtrip mismatch: {reloaded.server_url!r} != {clean_url!r}"
            )
        reloaded_key = get_secret_with_fallback(
            profile_name=e2e_profile,
            key="api_key",
            provider=reloaded.secrets_provider,
            secrets_path=e2e_secrets_path,
        )
        if reloaded_key != api_key:
            raise RuntimeError("API key secret roundtrip mismatch")
        cfg_text = default_config_path().read_text(encoding="utf-8")
        if api_key in cfg_text:
            raise RuntimeError("API key leaked into config.toml")

        # 4. Prepare sample media folder if not provided and ensure it has media files
        if media_dir is None:
            media_dir = Path(tempfile.mkdtemp(prefix="immich-e2e-media-"))
            created_temp_media = True
            create_sample_png(
                media_dir / "E2EAlbum",
                f"e2e_sample_{os.urandom(4).hex()}.png",
            )
        elif not media_dir.is_dir() or not any(
            p.is_file() for p in media_dir.rglob("*")
        ):
            raise RuntimeError(
                f"IMMICH_E2E_MEDIA_DIR must be a non-empty directory of files: {media_dir}"
            )

        config_state = {
            "server": clean_url,
            "api_key": api_key,
            "skip-ssl": False,
        }
        upload_state = {
            "path": str(media_dir),
            "folder-album": "FOLDER",
        }
        upload_adv = {
            "concurrent-tasks": {"enabled": True, "value": 2},
        }

        _run_checked_scenario(
            name="upload-folder-dry-run",
            tab_key="upload-folder",
            config_state=config_state,
            tab_state=upload_state,
            binary_path=resolved_binary,
            api_key=api_key,
            dry_run=True,
            advanced_state=upload_adv,
        )

        baseline_count = verify_immich_has_assets(clean_url, api_key)

        _run_checked_scenario(
            name="upload-folder-real",
            tab_key="upload-folder",
            config_state=config_state,
            tab_state=upload_state,
            binary_path=resolved_binary,
            api_key=api_key,
            dry_run=False,
            advanced_state=upload_adv,
        )

        after_count = verify_immich_has_assets(clean_url, api_key)
        if after_count <= baseline_count:
            raise RuntimeError(
                f"Real upload exited 0, but Immich asset count did not increase "
                f"(before={baseline_count}, after={after_count})"
            )

        _run_checked_scenario(
            name="upload-folder-duplicate-dry-run",
            tab_key="upload-folder",
            config_state=config_state,
            tab_state=upload_state,
            binary_path=resolved_binary,
            api_key=api_key,
            dry_run=True,
            advanced_state=upload_adv,
        )

        _run_checked_scenario(
            name="stack-dry-run",
            tab_key="stack",
            config_state=config_state,
            tab_state={},
            binary_path=resolved_binary,
            api_key=api_key,
            dry_run=True,
        )

        # 5. Exercise real RunController + embedded alacritty_pty execution,
        # transcript persistence, history recording, and secret redaction.
        pty_plan, _ = _build_checked_plan(
            name="upload-folder-pty-dry-run",
            tab_key="upload-folder",
            config_state=config_state,
            tab_state=upload_state,
            binary_path=resolved_binary,
            api_key=api_key,
            dry_run=True,
            advanced_state=upload_adv,
        )
        e2e_profile_dir = profile_dir(e2e_profile)
        profile_dir_existed = e2e_profile_dir.exists()
        pty_record, pty_log = execute_plan_via_run_controller(
            pty_plan,
            profile_name=e2e_profile,
        )
        if api_key and api_key in pty_log:
            raise RuntimeError(
                "E2E scenario 'upload-folder-pty-dry-run' leaked API key in run log"
            )
        history_path = history_file_path(e2e_profile)
        if not history_path.is_file():
            raise RuntimeError(
                f"E2E scenario 'upload-folder-pty-dry-run' did not persist history at {history_path}"
            )
        history_text = history_path.read_text(encoding="utf-8")
        if pty_record.run_id not in history_text:
            raise RuntimeError(
                "E2E scenario 'upload-folder-pty-dry-run' missing run record in history.toml"
            )
        if api_key and api_key in history_text:
            raise RuntimeError(
                "E2E scenario 'upload-folder-pty-dry-run' leaked API key in history.toml"
            )
    finally:
        SecretStore.clear_secret(e2e_profile, "api_key")
        if e2e_secrets_path is not None:
            e2e_secrets_path.unlink(missing_ok=True)
        if e2e_profile_dir is not None and not profile_dir_existed:
            shutil.rmtree(e2e_profile_dir, ignore_errors=True)
        if created_temp_media and media_dir is not None:
            shutil.rmtree(media_dir, ignore_errors=True)
        if temp_bin_dir is not None:
            shutil.rmtree(temp_bin_dir, ignore_errors=True)
