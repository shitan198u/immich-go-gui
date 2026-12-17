# Immich-Go GUI — Agent Guide

Repo-specific constraints and verification rules for `immich-go-gui`. Keep changes minimal and avoid drive-by refactors (especially splitting `app.py`) unless requested.

## 1. Environment & Verification

- **Python**: Always use `uv run …` and `uv sync --dev` (never system `pip` or bare `python`).
- **GitHub CLI**: Use normal local auth; override CI env leaks with `unset GITHUB_TOKEN GH_TOKEN; export GH_PROMPT_DISABLED=1 NO_COLOR=1`.
- **Headless Qt / pytest (Linux)**: Requires `libegl1 libgl1 libxkbcommon-x11-0`. Always set `QT_QPA_PLATFORM=offscreen` for any Qt-based command (`pytest`, `app.py --smoke-test-terminal`, `app.py --smoke-test-gui`, or ad-hoc `PySide6` scripts) — omitting it aborts with `SIGABRT` and drops a Python coredump in `QGuiApplicationPrivate::createPlatformIntegration()`. Run `QT_QPA_PLATFORM=offscreen xvfb-run uv run pytest -n auto --dist loadscope`.
- **Hooks & Branching**: Git hooks live in `.githooks/` (`git config core.hooksPath .githooks`). Target `master` via PR using Conventional Commits (`fix:`, `feat:`, `chore:`, `test:`, `docs:`, `ci:`) for Release Please.
- **Pre-Commit / Pre-PR Gate**: Run before committing or opening PRs:
  ```bash
  uv run pre-commit run --all-files
  uv run ty check core/
  uv run python app.py --self-test            # prefix --smoke-test-gui / --smoke-test-terminal with QT_QPA_PLATFORM=offscreen on headless Linux
  uv run python scripts/sync_version.py --check
  uv run python scripts/sync_test_count.py --check
  ```

## 2. Architecture & Invariants

`app.py` (Qt UI) → `core/*` (Qt-free logic) → `immich-go` (external CLI binary)

- **`core/` is Qt-free**: All command building, validation, secrets, binary management, and PTY run engine must stay testable without `PySide6`.
- **`core/flags.toml` is the SSOT** for tab metadata and flags (`core/flag_registry.py` → `REGISTRY`). Never add flags in Python instead of `flags.toml`.
- **Flag emission & state**: A flag reaches CLI argv iff the user explicitly set it:
  - `mode = "simple"` (`form_state.{tab}.{key}`): emit when value ≠ TOML/CLI default.
  - `mode = "advanced"` (`form_state.advanced.{tab}.{key}`): emit only when its enable checkbox is checked.
  - `hidden = true`: structural flags (e.g., `from-dry-run`).
  - `form_state` is session-only under schema v3 (never persisted).
- **Serverless tabs & URL validation**: `SERVER_REQUIRED_TABS` (`archive-*`) must **never** emit `--server`, `--api-key`, `--client-timeout`, or block on connection failure. Always run `normalize_server_url()` before `validate_server_url()`. Use `validate_state()` (with glob expansion) on Preview/Run and `validate_state_light()` for the debounced status card.
- **Secrets & SSL**: Never emit API keys in argv or logs; inject via `secret_env` in `flags.toml` + `build_environment()` (`IMMICH_GO_*`), and redact displays with `mask_command_for_display()` (show env var names only). Persist in OS keyring or `0600` `secrets.toml` fallback (`save_secret_with_fallback()` only raises `OSError` — callers must handle it). Both POSIX and Windows pass secrets strictly in memory to the embedded `alacritty_pty` child process (`prepare_pty_environment()`) and redact saved transcripts (`redact_secrets()`). SSL bypass adds a plan warning + UI banner and propagates to source flags on `immich-to-immich` tabs. Overlap protection is enforced in-process by a single active `RunController` on `RunsPage`.
- **Qt & async invariants**: `QTimer.timeout` and `QPlainTextEdit.textChanged` emit no args; `QAction.triggered` emits `bool`. `check_for_application_updates()` runs on `QThreadPool` (`QRunnable` + `Signal`) and must never block the GUI thread.

## 3. Testing, Packaging & Releases

<<<<<<< HEAD
- **Suite Metrics**: **599 tests across 33 modules** (75% `core` coverage gate in Linux CI). Normalize Windows paths in assertions with `_norm_argv(...)`; golden command states live in `tests/fixtures/command_states/*.json`.
=======
- **Suite Metrics**: **586 tests across 33 modules** (75% `core` coverage gate in Linux CI). Normalize Windows paths in assertions with `_norm_argv(...)`; golden command states live in `tests/fixtures/command_states/*.json`.
>>>>>>> 35d3904 (feat(packaging): build and verify official Flatpak bundle)
- **Nuitka runtime data files** (must stay bundled in `app.py` pragmas and `.github/actions/build-and-verify`): `core/flags.toml`, `core/fixtures/cli_help/{version}/*` (`scripts/capture_cli_help.py`), `assets/icons/*`, `immich-go-gui.png`, `.ico` (Windows), `.icns` (macOS; `scripts/generate_build_icons.py`).
- **Versioning**: `pyproject.toml` is version SSOT (`uv run python scripts/sync_version.py`); `.github/release-please-config.json` `extra-files` syncs `docs/README.md` and `docs/developer-guide/ci-cd-and-releases.md`.
- **CI/Releases**: `pr-fast-feedback.yml` and `release.yml` share `.github/actions/build-and-verify`. CI builds are unsigned (Windows SmartScreen / macOS Gatekeeper warnings expected).
