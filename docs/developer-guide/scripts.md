# Scripts

Maintenance scripts in `scripts/` are Qt-free Python utilities. Run them with `uv`:

```bash
uv run scripts/<script>.py
```

## ci_gate.py

Classifies changed files into PR Fast Feedback CI gates (`run_tests`, `run_quality`, `run_security`, `run_docs`, `smoke_linux`, `smoke_windows`, `smoke_macos`). Stdlib-only so `analyze-changes` can run it before dependencies are installed.

**Usage:**

```bash
python3 scripts/ci_gate.py \
  --base "$BASE_SHA" --head "$HEAD_SHA" \
  --head-ref "$HEAD_REF" --event "$EVENT_NAME" \
  --labels "label1,label2" --github-output "$GITHUB_OUTPUT"
```

**What it does:**

1. Reads `git diff --name-only BASE...HEAD` (or forces all gates for `workflow_dispatch` / `release-please--*` PRs).
2. Applies explicit path rules for tests, quality, docs, and per-OS compiled smoke.
3. Semantically compares `pyproject.toml` runtime metadata and the `uv.lock` runtime dependency closure so dev-only bumps skip compiled smoke.
4. Honors `verify-build` (force all smokes) and `macos` (strict macOS completion) labels.

**When to run:** Automatically in `.github/workflows/pr-fast-feedback.yml`; unit tests live in `tests/test_ci_gate.py`.

## capture_cli_help.py

Captures immich-go `--help` output into versioned test fixtures.

**Purpose:** Keep `TAB_ALLOWED_FLAGS` and CLI contract tests aligned with the installed immich-go binary.

**Usage:**

```bash
uv run scripts/capture_cli_help.py
```

**What it does:**

1. Locates the immich-go binary via `core/binary_manager.get_binary_path()`
2. Runs `--help` for each target subcommand (upload, archive, stack variants)
3. Writes text files to `core/fixtures/cli_help/{version}/`
4. Generates a manifest JSON with capture metadata

**Target commands** include root, all upload/archive subcommands, and stack — matching the 11 GUI tabs.

**When to run:** After upgrading immich-go or when adding a new tab/subcommand.

## sync_version.py

Synchronizes the application version from `pyproject.toml` (SSOT) across versioned documentation markers (`<!-- x-release-please-version -->`).

```bash
uv run python scripts/sync_version.py          # Update files
uv run python scripts/sync_version.py --check  # Verify in CI / pre-commit
```

## sync_test_count.py

Collects pytest test and module counts and keeps documentation metrics synchronized.

```bash
uv run python scripts/sync_test_count.py --sync   # Update docs
uv run python scripts/sync_test_count.py --check  # Verify in CI / pre-commit
```

## generate_build_icons.py

Generates platform packaging icons (`.ico` for Windows, `.icns` for macOS) from `immich-go-gui.png`.

```bash
uv run python scripts/generate_build_icons.py
```

## verify_release_assets.py

Verifies release asset presence, naming, and SHA-256 checksum manifest integrity during release publishing.

```bash
uv run python scripts/verify_release_assets.py --help
```

## scripts/e2e/

Helper shell scripts for provisioning and running end-to-end verification against a disposable Immich Docker stack:

- `scripts/e2e/dev_immich.sh` — manage a local disposable Immich server for interactive testing
- `scripts/e2e/provision_immich.sh` — automated Immich provisioning used by CI real E2E smoke runs

## build_flatpak.sh

Packages the compiled `AppDir` payload with the embedded Alacritty PTY into a self-contained single-file `.flatpak` bundle (`Immich-Go-GUI-<version>-Linux-x86_64.flatpak`) targeting `org.freedesktop.Platform//26.08`.

**Usage:**

```bash
scripts/build_flatpak.sh <version> [app_dir] [release_tag]
```

The optional `release_tag` is the published GitHub release tag (e.g. `v1.8.0` or `test-1.0.0-test-r123`) used for the metainfo details URL; when omitted, `v<version>` is used.

## verify_packaged_linux.sh

Verifies compiled Linux binaries and packaged deliverables locally and in clean containers after Nuitka, Flatpak, and `nfpm` builds complete.

**Usage:**

```bash
scripts/verify_packaged_linux.sh <version> [screenshot_dir]
```

**What it does:**

1. Runs `--self-test`, `--smoke-test-gui --smoke-screenshot`, and `--smoke-test-terminal` under `xvfb-run` on `app.dist/Immich-Go-GUI`, extracted `.tar.gz`, `.AppImage` (`--appimage-extract-and-run`), and the user-installed `.flatpak` bundle.
2. Starts minimal `ubuntu:22.04` (AppImage), `ubuntu:24.04` (`.deb`), and `fedora:41` (`.rpm`) Docker containers concurrently, launches Xvfb on `:99`, and runs `--self-test` plus `--smoke-test-gui --smoke-screenshot` inside each container.

## collect_appimage_libs.py

Collects non-excluded system shared libraries (such as `libxkbcommon-x11.so.0` and `libxcb-*`) into `AppDir/usr/lib` by walking direct `DT_NEEDED` ELF dependencies while skipping the AppImage excludelist and ABI-sensitive host desktop libraries.

## Related Documentation

- [Testing](testing.md) — Fixture regeneration workflow
- [Adding Tabs and Flags](adding-tabs-and-flags.md) — When to capture new CLI help
