# CI/CD and Releases

## Branching Policy

| Branch | Purpose |
|--------|---------|
| `master` | Production; primary target for pull requests and Release Please version bumps |
| Feature branches | Target `master` via pull request |

Pull requests go directly to `master`. Use **squash merge** when appropriate to keep Release Please commit history clean.

## GitHub Actions Workflows

| Workflow | File | Trigger | Purpose |
|----------|------|---------|---------|
| CI Checks | `.github/workflows/ci.yml` | Push to `master` | `ty` type check, pre-commit, parallel multi-OS pytest, `--self-test` |
| PR Fast Feedback | `.github/workflows/pr-fast-feedback.yml` | PR to `master` | Path-gated unit tests & per-platform conditional compiled/packaged smoke (`verify`, `verify-macos`), docs build/link check, quality checks, dependency security audit |
| CodeQL | `.github/workflows/codeql.yml` | Push/PR/schedule | Python security scanning |
| Release Please | `.github/workflows/release-please.yml` | Push to `master` | Automated version bump PR |
| Release Build | `.github/workflows/release.yml` | Tag `v[0-9]*` or manual | Pytest gate, Draft creation (`isDraft` guarded), parallel OS builds/verification, 12-asset + SHA-256 verification (leaves production releases as a verified Draft; auto-publishes prereleases) |
| Manual Prerelease | `.github/workflows/manual-prerelease.yml` | Manual dispatch | Pre-release builds (ignores non-`vX.Y.Z` tags such as `test-*` when computing baseline) |
| Docs | `.github/workflows/docs.yml` | Release published (non-prerelease) or manual | MkDocs build, link check, GitHub Pages deploy |

## Release Please

Configuration files:

- `.github/release-please-config.json`
- `.github/.release-please-manifest.json`

When merging to `master`, Release Please opens a version bump PR (`release-please--*`). On merge (requiring `secrets.RELEASE_PLEASE_TOKEN` PAT — workflow fails fast if missing instead of falling back to `GITHUB_TOKEN`), it pushes the `v[0-9]*` git tag (`force-tag-creation: true`) and opens a **Draft** GitHub Release (`draft: true`). `release.yml` prepares the Draft release (rejecting manual `workflow_dispatch` on non-prerelease `v*` tags, isolating manual branch dispatches under `test-{VERSION}-r{RUN_ID}`, and refusing to modify or overwrite already-published releases where `isDraft != true`), compiles and uploads all 3 platforms independently (`fail-fast: false`), verifies all **12 expected assets** (`9` deliverables + `3` `SHA256SUMS.txt` manifests) plus required `sha256:` digests via `scripts/verify_release_assets.py`, and exits green with a **verified Draft** ready for review. Whenever you are ready, click **Publish release** in the GitHub Releases UI (keeping *Set as the latest release* checked); that human action automatically triggers `docs.yml` (`on: release: types: [published]`) to deploy the website only once the release is live.

Release Please bumps `pyproject.toml`, `core/version.py`, the manifest, and the sync-tracked docs, but **not** `uv.lock`. A separate `release-lock-refresh.yml` workflow runs on `release-please--*` PRs, runs `uv lock`, and commits the refreshed lockfile (normally a single root-version line) to the release PR branch, so the tracked lockfile never records a stale project version when the release merges. The refresh is idempotent and retries with a rebase if the release branch advances. `manual-prerelease.yml` needs the `actions: write` permission because it dispatches `release.yml` explicitly — it pushes the prerelease tag with `GITHUB_TOKEN`, which intentionally does not trigger other workflows (so `docs.yml` does not deploy prerelease docs).

To recover an incomplete or failed `v*` production tag release, re-run the original tag-push workflow run once fixes are ready — never manually dispatch `workflow_dispatch` against a stable `v*` tag (both `prepare-release` and `scripts/verify_release_assets.py` reject non-prerelease `v*` tags for `--prerelease`).

**Important:** Update `.github/.release-please-manifest.json` when performing manual version bumps so Release Please tracks the correct baseline. On each release PR, also update the `date="YYYY-MM-DD"` attribute on `<release>` in `packaging/linux/immich-go-gui.appdata.xml` and `packaging/linux/immich-go-gui.metainfo.xml` (`scripts/sync_version.py` syncs only the version string and intentionally avoids reading the system clock so CI checks remain deterministic).

Current version is defined in `pyproject.toml` (e.g. `1.8.1`<!-- x-release-please-version -->).

## Release Artifacts

Built with Nuitka (directives embedded at top of `app.py`):

| Platform | Formats |
|----------|---------|
| Windows | Setup `.exe`, portable `.zip` |
| macOS | `.dmg` app bundle |
| Linux | AppImage (plus `.zsync` update file), `.deb`, `.rpm`, `.tar.gz`, `.flatpak` |

### Artifact Naming Convention

All packages include version and architecture:

```text
Immich-Go-GUI-{VERSION}-{OS}-{ARCH}.{ext}
```

Examples:

- `Immich-Go-GUI-1.8.0-Windows-x86_64-Setup.exe`
- `Immich-Go-GUI-1.8.0-x86_64.AppImage`


The AppImage is built with `appimagetool -u "gh-releases-zsync|shitan198u|immich-go-gui|latest|Immich-Go-GUI-*-x86_64.AppImage.zsync"` (see `.github/actions/build-and-verify/action.yml`), which embeds update information and generates the `.zsync` file (the build fails if the `.zsync` is missing or empty). The `gh-releases-zsync` scheme (not a pinned `zsync|<url>`) resolves `/releases/latest`, so starting with `v1.8.0` (the first release shipping `.zsync`), an image built as `1.8.0` can delta-update to `1.9.0+`. The publish gate in `scripts/verify_release_assets.py` requires the `.zsync` as a Linux deliverable and includes it in the Linux `SHA256SUMS.txt` manifest, so the AppImage can self-update in place via `appimageupdatetool`.

## Packaging Configs

| Platform | Config |
|----------|--------|
| Windows | `packaging/windows/installer.iss` (Inno Setup) |
| Linux DEB/RPM | `packaging/linux/nfpm.yaml` |
| Linux Flatpak | `packaging/linux/flatpak/io.github.shitan198u.immich-go-gui.yml` |
| Linux desktop entry | `packaging/linux/immich-go-gui.desktop` |
| Linux Flatpak build | `scripts/build_flatpak.sh` |
| Linux verification | `scripts/verify_packaged_linux.sh` |
| Reusable build/verify action | `.github/actions/build-and-verify/action.yml` |

### Build Rules

- **App icons:** `immich-go-gui.ico` (Windows) and `immich-go-gui.icns` (macOS) in the repo root. Regenerate from `immich-go-gui.png` with `uv run python scripts/generate_build_icons.py` (requires Pillow; dev-only, not a runtime dependency).
- **Inno Setup output:** `OutputDir=..\..\` — build action moves `.exe` files back to workspace root before packaging/artifact upload.
- **Pinned packaging tools:** Versions in `release.yml` (and defaults in `.github/actions/build-and-verify/action.yml`): `APPIMAGETOOL_VERSION` (`1.9.1`, run with `--appimage-extract-and-run`), `CREATE_DMG_VERSION` (`8.1.0`), and `NFPM_VERSION` (`2.47.0`).

## Compiled & Packaged Runtime Verification

`.github/actions/build-and-verify/action.yml` compiles the Nuitka desktop binary, builds each OS deliverable, and executes end-to-end runtime smoke checks before any release artifact is published:

| Platform | Deliverables verified | Container / Installer checks |
|----------|-----------------------|------------------------------|
| **Linux** | Standalone `app.dist`, portable `.tar.gz`, `.AppImage`, `.flatpak`, `.deb`, `.rpm` | `scripts/verify_packaged_linux.sh` runs `--self-test`, `--smoke-test-gui --smoke-screenshot`, and `--smoke-test-terminal` on standalone, portable, AppImage, and installed `.flatpak` builds under `xvfb-run`, then runs `.AppImage` in a minimal `ubuntu:22.04` container (without host xcb/xkbcommon packages) alongside `.deb` in `ubuntu:24.04` and `.rpm` in `fedora:41` Docker containers concurrently under `Xvfb`. |
| **Windows** | Standalone `.exe`, portable `.zip`, Inno Setup installer | Runs `--self-test`, `--smoke-test-gui` (with `IMMICH_GO_GUI_SMOKE_SCREENSHOT`), and `--smoke-test-terminal` on standalone and portable builds; silently installs (`/VERYSILENT`), launches the installed binary, and verifies silent uninstall (`unins000.exe`). |
| **macOS** | `.app` bundle, `.dmg` disk image | Validates `Info.plist` with `plutil`, runs `--self-test` and `--smoke-test-gui --smoke-screenshot` with `IMMICH_GO_GUI_HEADLESS=1`, mounts the `.dmg` via `hdiutil attach`, copies the `.app` out, and launches the copied bundle. |

In `pr-fast-feedback.yml`, `analyze-changes` runs `scripts/ci_gate.py`, which classifies changed files into independent gates before any heavy runner starts: unit tests, quality checks, dependency security scans, docs build/link checks (`docs/**`, `mkdocs.yml`, `overrides/**`), and per-platform compiled/packaged smoke (`smoke_linux`, `smoke_windows`, `smoke_macos`). Unit tests and conditional compiled/packaged smoke run on dedicated static jobs per OS: `verify-linux`, `verify-windows`, and `verify-macos` — ensuring `pytest` finishes before `./.github/actions/build-and-verify` mutates `core/version.py` and allowing a single re-run to retry both macOS tests and the macOS DMG build together.

The compiled/packaged smoke steps run automatically on Release Please PRs (`release-please--*`), PRs touching entrypoint, runtime `core/`/`gui/`/`crates/`/packaging/assets or build/release workflow files, or whenever the `verify-build` PR label is applied. Platform packaging changes gate only the matching OS smoke (for example, `packaging/linux/**` runs Linux smoke without DMG/Windows builds). Dependency-only PRs are inspected semantically: `pyproject.toml` changes to runtime `[project]` metadata and `uv.lock` changes inside the runtime dependency closure trigger common smoke, while dev-only tool bumps (Ruff, pytest plugins, docs tooling) skip compiled builds; all manifest changes still run tests, quality, and dependency security scans. Docs-only PRs skip the code matrix and run `📚 Docs Check` (`mkdocs build --strict` + offline lychee link/asset check) instead. All smoke steps stay off for CI-plumbing-only edits unless forced by the `verify-build` label, and the PR success comment lists each gate as passed or path-skipped.

Real macOS test/build failures and started jobs that time out or cancel (`runner_name` assigned / steps started) block every PR via `✅ Fast Feedback Complete`; only pre-start macOS runner-queue drops (`cancelled` / `abandoned` with no runner assigned and `0` steps) warn non-blockingly on routine PRs while strictly blocking `release-please--*`, `verify-build`, and `macos` labeled PRs. Rendered screenshots are uploaded as `pr-smoke-screenshots-{os}` (and `release-smoke-screenshots-{os}` in `release.yml`). See [Testing](testing.md) for the GUI smoke test flags and `scripts/ci_gate.py` for the exact path rules.

## Local Nuitka Builds

See [CONTRIBUTING](../CONTRIBUTING.md) for per-OS Nuitka commands.

### Python version pin

`requires-python = ">=3.13.0, <3.14"` is intentional. Release builds
use Nuitka, which must be validated against each new CPython minor
version before the pin can be widened. Do not widen this range without
a full Nuitka smoke-build pass on all three platforms.

## Tooling Conventions

- **Package manager:** Always use `uv` (`uv sync`, `uv run pytest`, `uv run app.py`)
- **GitHub CLI:** Use standard user auth for `gh` commands locally; do not pass `GITHUB_TOKEN`/`GH_TOKEN` overrides
- **Lint/format:** Ruff via pre-commit
- **Type checking:** `ty` via pre-commit (`core/`)

## Dependabot

Configured in `.github/dependabot.yml` for GitHub Actions and `uv` dependency updates (with grouped Python updates and an open PR limit of 10).

## Conventional commits

Release Please groups commits by type. Prefer:

```text
feat: …    fix: …    docs: …    sec: …    refactor: …
test: …    ci: …     chore: …
```

See [CONTRIBUTING](../CONTRIBUTING.md) for the full contributor workflow.
