# Testing

<<<<<<< HEAD
The test suite lives in `tests/` (599 tests across 33 modules) using `pytest` and `pytest-qt`.
=======
The test suite lives in `tests/` (586 tests across 33 modules) using `pytest` and `pytest-qt`.
>>>>>>> 35d3904 (feat(packaging): build and verify official Flatpak bundle)

## Running Tests

```bash
uv sync --dev
uv run pytest
```

For faster full-suite runs using `pytest-xdist` (matching CI):

```bash
uv run pytest -n auto --dist loadscope
```

### Headless Linux

CI runs Linux tests with offscreen Qt and xvfb:

```bash
QT_QPA_PLATFORM=offscreen xvfb-run uv run pytest
```

Required system packages on Ubuntu (see `.github/workflows/ci.yml`):

- `xvfb`, `libxkbcommon-x11-0`, `libxcb-cursor0`, and related XCB libraries

macOS and Windows run `uv run pytest` directly without xvfb.

## Test Categories

### Golden Command Tests

Verify that form state produces the expected `CommandPlan` argv and env for each tab. Fixtures live in `tests/fixtures/command_states/`.

Example pattern:

```python
def test_golden_upload_folder(gui):
    gui.toggle_advanced(False)
    gui.inputs["upload-folder"]["path"].setText("/photos")
    plan = gui.build_plan(dry_run=False)
    assert _norm_argv(plan.argv) == _norm_argv([...])
    assert plan.env.get("IMMICH_GO_UPLOAD_API_KEY") == "test-key"
    assert not any("--api-key" in p for p in plan.argv)
```

Key assertions:

- Correct command tokens for the tab
- Secrets in env, not argv
- Serverless tabs omit server flags

### Cross-Platform Path Normalization

All argv comparisons MUST use `_norm_argv()`:

```python
def _norm_argv(argv):
    # Strips Windows drive letters (C:, D:)
    # Normalizes backslashes to forward slashes
    ...
```

This ensures tests pass on Linux, macOS, and Windows CI runners.

### Headless Terminal Mocks

`Runs` execution tests stub `RunController` or pass a `session_factory` wrapping `alacritty_pty.PtySession.new_virtual(...)` with a controllable `poll_exit()` result:

```python
class _FakeSession:
    def __init__(self, inner, exit_code=0):
        self._inner = inner
        self._exit_code = exit_code

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def poll_exit(self):
        return self._exit_code


def fake_factory(*, argv, env, cwd, cols, rows, scrollback):
    inner = alacritty_pty.PtySession.new_virtual(
        cols=cols, rows=rows, scrollback=scrollback
    )
    inner.feed_bytes(b"RUN_OK\r\n")
    return _FakeSession(inner, exit_code=0)
```

This tests full ANSI rendering, scrollback, and Find without spawning external processes or desktop terminal emulators.

### GUI & Compiled Smoke Tests

`app.py` provides built-in smoke entrypoints used locally and against compiled/packaged builds in CI (see `.github/actions/build-and-verify/action.yml` and `scripts/verify_packaged_linux.sh`):

| Flag | Behavior |
|------|----------|
| `--self-test` | Loads `core/flags.toml`, builds a `CommandPlan`, and validates config/binary helpers without opening a window |
| `--smoke-test-gui` | Opens `ImmichGoGUI` against an isolated temp config (`IMMICH_GO_GUI_HEADLESS=1`), walks sidebar pages, sub-tabs, and Light/Dark themes, and fails on any `QtCriticalMsg`, `QtFatalMsg`, or uncaught exception |
| `--smoke-screenshot PATH` | Optional screenshot output path (also configurable via `IMMICH_GO_GUI_SMOKE_SCREENSHOT`) |
| `--smoke-test-terminal` | Exercises the embedded `alacritty_pty` + `TerminalCanvas` PTY session until sentinel completion |

### Isolated Local Immich Dev Environment

Run an isolated local Docker Immich test server (loopback port `22840`, seeded sample images, and isolated `XDG_CONFIG_HOME` profile so real settings and keyrings stay untouched):

```bash
bash scripts/e2e/dev_immich.sh up      # provision server + seed sample-media + dev-test profile
bash scripts/e2e/dev_immich.sh status  # inspect containers and API health
bash scripts/e2e/dev_immich.sh gui     # launch GUI connected to http://127.0.0.1:22840
bash scripts/e2e/dev_immich.sh e2e     # run --smoke-test-e2e against dev Immich
bash scripts/e2e/dev_immich.sh reset   # wipe data and re-provision fresh server
bash scripts/e2e/dev_immich.sh down    # tear down containers and cache dir
```

```bash
QT_QPA_PLATFORM=offscreen xvfb-run -a uv run python app.py --smoke-test-gui --smoke-screenshot /tmp/smoke.png
```### CLI Contract Tests

`core/cli_contract.py` compares:

- `TAB_ALLOWED_FLAGS` against captured CLI help fixtures
- Live binary `--help` output (when binary present)

Fixtures are stored in `core/fixtures/cli_help/{version}/` (bundled at runtime; also used by tests).

## Fixtures

| Directory | Contents |
|-----------|----------|
| `core/fixtures/cli_help/` | Captured `--help` text per immich-go version (runtime + tests) |
| `tests/fixtures/command_states/` | Golden JSON form states per tab |

## Regenerating CLI Help Fixtures

When immich-go releases a new version:

1. Install or download the new binary to `~/.immich-go-gui/bin/{version}/`
2. Run the capture script:

```bash
uv run scripts/capture_cli_help.py
```

3. Update `core/flags.toml` if flags changed
4. Run tests and fix any golden fixture drift

See [Scripts](scripts.md) for script details.

## Writing New Tests

1. Use the `gui` pytest fixture (pytest-qt) for widget interaction
2. Call `gui.build_plan()` rather than clicking Run (avoids subprocess)
3. Always `_norm_argv()` when comparing paths in argv
4. Mock network, subprocess, and keyring for unit tests
5. Use `pyfakefs` for filesystem tests where applicable

## Pre-commit

Local lint/format checks via pre-commit:

```bash
uv run pre-commit run --all-files
```

Configured in `.pre-commit-config.yaml`: trailing whitespace, YAML check, Ruff lint/format, and `ty` type checking of `core/`.

## CI Matrix

| Workflow | Trigger | Platforms / Checks |
|----------|---------|--------------------|
| `ci.yml` | Push to `master` | `ubuntu-22.04`, `macos-latest`, `windows-latest` (`pytest -n auto --dist loadscope --cov=core --cov-fail-under=75`, `ty`, pre-commit, `--self-test`) |
| `pr-fast-feedback.yml` | PR to `master` | Consolidated per-OS `verify` (`linux`/`windows`) & `verify-macos` (`macos`) jobs running `pytest` + conditional compiled Nuitka & packaged container smoke (forced via `verify-build` label), plus security audit and CodeQL |
| `release.yml` | Tag `v[0-9]*` / manual | `pytest` gate + full multi-OS Nuitka build, packaging, and runtime verification |

See [CI/CD and Releases](ci-cd-and-releases.md).
