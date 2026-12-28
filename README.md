<div align="center">
  <img src="docs/assets/logo.png" alt="Immich-Go GUI Logo" width="76" height="76">
  <h1>Immich-Go GUI</h1>
  <p>Cross-platform desktop front-end for <a href="https://github.com/simulot/immich-go">immich-go</a> — configure bulk upload, archive, stack, and background backup jobs visually with masked command previews and an embedded Alacritty terminal.</p>

  <p>
    <a href="https://github.com/shitan198u/immich-go-gui/releases/latest"><img src="https://img.shields.io/github/v/release/shitan198u/immich-go-gui?style=flat-square&color=C84020&labelColor=151A1E&label=release" alt="Latest Release"></a>
    <a href="https://github.com/simulot/immich-go"><img src="https://img.shields.io/badge/immich--go-0.32.0%20tested-4FB3A4?style=flat-square&labelColor=151A1E" alt="immich-go 0.32.0 tested"></a>
    <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.13-3776AB?style=flat-square&labelColor=151A1E" alt="Python 3.13"></a>
    <a href="LICENSE.txt"><img src="https://img.shields.io/badge/license-MIT-6B757D?style=flat-square&labelColor=151A1E" alt="MIT License"></a>
    <a href="https://shitan198u.github.io/immich-go-gui/"><img src="https://img.shields.io/badge/docs-online-4FB3A4?style=flat-square&labelColor=151A1E" alt="Documentation Website"></a>
  </p>

  <p>
    <a href="https://shitan198u.github.io/immich-go-gui/"><strong>Documentation</strong></a>
    &nbsp;&middot;&nbsp;
    <a href="#download-and-installation"><strong>Download</strong></a>
    &nbsp;&middot;&nbsp;
    <a href="#screenshots"><strong>Screenshots</strong></a>
    &nbsp;&middot;&nbsp;
    <a href="https://shitan198u.github.io/immich-go-gui/support/"><strong>Support</strong></a>
    &nbsp;&middot;&nbsp;
    <a href="CHANGELOG.md"><strong>Changelog</strong></a>
  </p>
</div>

<br>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshots/upload-dark.webp">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/screenshots/upload-light.webp">
  <img src="docs/assets/screenshots/upload-dark.webp" alt="Immich-Go GUI Upload tab showing folder import options, profile selector, and Ready status">
</picture>

## Overview

`immich-go` is a powerful CLI for bulk [Immich](https://immich.app/) media workflows, but managing long flag lists, multiple servers, and API credentials manually is error-prone. **Immich-Go GUI** provides a PySide6 desktop interface that keeps every command transparent, validated, and secret-safe before execution.

- **11 CLI-parity workflow tabs** covering every current `immich-go` upload, archive, and stack subcommand
- **Zero-leak secret handling** — API keys stored in the OS keyring by default (with a `0600` `secrets.toml` fallback if the keyring is unavailable or disabled — see [Security & Privacy](docs/user-guide/security-and-privacy.md)), passed strictly in memory via `IMMICH_GO_*` environment variables, and redacted in previews and transcripts
- **Masked command preview & dry run** — inspect the exact constructed command and flag sources before transferring files
- **Embedded Runs terminal** — live Alacritty-backed PTY with transcript search, cancellation, and per-profile run history
- **Automated Backup Monitor** — real-time folder watching, debounced uploads, schedules, and network policies
- **Multi-server profiles** — switch cleanly between home, family, and staging instances with isolated configs and secrets
- **Managed binary downloads** — download compatible `immich-go` releases with SHA256 verification

New to the app? Start with **[Choose Your Workflow](docs/user-guide/choose-your-workflow.md)** and **[Getting Started](docs/user-guide/getting-started.md)**.

## Capabilities

| Area | Highlights |
|------|------------|
| **Workflows** | Upload & archive from local folder, Google Takeout, iCloud, Picasa, and Immich; plus `stack` |
| **Execution** | Embedded `alacritty_pty` terminal, interactive TUI output, run history, and safe single-run locking |
| **Automation** | Backup Monitor with real-time folder watching, scheduled rescans, Wi-Fi rules, and tray mode |
| **Security** | OS keyring storage, in-memory env injection, masked previews, transcript redaction, SSL bypass banner |
| **CLI Parity** | Simple defaults for everyday tasks; Advanced mode exposes the full `core/flags.toml` flag surface |
| **Platforms** | Windows installer/portable, macOS Apple Silicon DMG, Linux AppImage, Flatpak, `.deb`, `.rpm`, and tarball |

## Screenshots

<details>
<summary><strong>Walkthrough clip (GIF)</strong></summary>
<br>
<img src="immich-demo.gif" alt="Immich-Go GUI Walkthrough Demonstration">
</details>

<details>
<summary><strong>Additional views (Confirm Execution, Runs Terminal, Backup Monitor, Configuration)</strong></summary>
<br>

**Confirm Execution — Dry Run & Masked Preview**

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshots/confirm-dark.webp">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/screenshots/confirm-light.webp">
  <img src="docs/assets/screenshots/confirm-dark.webp" alt="Confirm Execution dialog with masked command preview">
</picture>

**Runs — Embedded Alacritty Terminal & History**

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshots/runs-dark.webp">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/screenshots/runs-light.webp">
  <img src="docs/assets/screenshots/runs-dark.webp" alt="Runs tab with embedded terminal output and completion summary">
</picture>

**Backup Monitor**

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshots/monitor-dark.webp">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/screenshots/monitor-light.webp">
  <img src="docs/assets/screenshots/monitor-dark.webp" alt="Backup Monitor tab with active folder watchers">
</picture>

**Configuration & Keyring**

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshots/config-dark.webp">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/screenshots/config-light.webp">
  <img src="docs/assets/screenshots/config-dark.webp" alt="Configuration tab with server test and OS keyring storage">
</picture>

</details>

## Architecture

Business logic in `core/` is strictly Qt-free and driven by `core/flags.toml` as the single source of truth.

```mermaid
flowchart LR
    classDef accent stroke:#4FB3A4,stroke-width:2px
    classDef primary stroke:#E1512E,stroke-width:2px
    classDef muted stroke:#6B757D,stroke-width:1.5px

    User["User<br/>forms & profiles"]:::muted
    UI["Qt UI Layer<br/>app.py · gui/"]:::muted
    Core["Qt-Free Core<br/>flags.toml · builder · keyring"]:::accent
    PTY["PTY Engine<br/>alacritty_pty"]:::muted
    CLI["immich-go CLI<br/>SHA256 verified"]:::primary
    Server[("Immich Server")]:::muted

    User --> UI --> Core -->|in-memory env| PTY --> CLI --> Server
```

See the **[Architecture Guide](docs/developer-guide/architecture.md)** for full module boundaries and security invariants.

## Download and Installation

### Pre-built Releases (recommended)

**[Download the latest release on GitHub →](https://github.com/shitan198u/immich-go-gui/releases/latest)**

Standalone Nuitka builds bundle Python, Qt, and the embedded terminal runtime — no setup required.

| Platform | Architecture | Packages |
|----------|--------------|----------|
| **Windows** | `x86_64` | `Setup.exe` installer · Portable `.zip` |
| **macOS** | `arm64` (Apple Silicon) | `.dmg` disk image |
| **Linux** | `x86_64` | `AppImage` · `Flatpak` bundle · `.deb` · `.rpm` · `.tar.gz` |

> **Unsigned builds:** Windows SmartScreen / Defender (occasional `Trojan:Win32/Wacatac.B!ml` false positive) and macOS Gatekeeper may warn on unsigned Nuitka binaries. Always download from [official GitHub Releases](https://github.com/shitan198u/immich-go-gui/releases/latest). See **[Platform Notes](docs/user-guide/platform-notes.md)** for Gatekeeper instructions and AppImage `chmod +x` tips.

### Run from Source

**Prerequisites:** Python **3.13**, [uv](https://docs.astral.sh/uv/getting-started/installation/), a C compiler/linker (`gcc`, Xcode Command Line Tools, or MSVC Build Tools), and network access to build the bundled `alacritty_pty` extension (`maturin` installs a Rust toolchain automatically if `cargo` is missing).

```bash
git clone https://github.com/shitan198u/immich-go-gui.git
cd immich-go-gui
uv sync --dev
uv run app.py
```

On first launch, the **Config** tab can download a compatible `immich-go` binary automatically.

## Documentation

Full documentation is published at **[https://shitan198u.github.io/immich-go-gui/](https://shitan198u.github.io/immich-go-gui/)** and mirrored under [`docs/`](docs/README.md):

| Section | Key Guides |
|---------|------------|
| **User Guide** | [Getting Started](docs/user-guide/getting-started.md) · [Choose Your Workflow](docs/user-guide/choose-your-workflow.md) · [Backup Monitor](docs/user-guide/monitoring.md) · [FAQ](docs/user-guide/faq.md) |
| **Operations** | [Configuration](docs/user-guide/configuration.md) · [Profiles](docs/user-guide/profiles.md) · [Security & Privacy](docs/user-guide/security-and-privacy.md) · [Troubleshooting](docs/user-guide/troubleshooting.md) |
| **Developer Guide** | [Architecture](docs/developer-guide/architecture.md) · [Core Modules](docs/developer-guide/core-modules.md) · [Testing](docs/developer-guide/testing.md) · [CONTRIBUTING](CONTRIBUTING.md) |
| **Reference** | [CLI Command Mapping](docs/reference/cli-command-mapping.md) · [Config Schema](docs/reference/config-schema.md) · [Environment Variables](docs/reference/environment-variables.md) |

## immich-go Compatibility

This release is tested against **[immich-go](https://github.com/simulot/immich-go) 0.32.0**. Upload semantics, metadata parsing, and CLI flag behavior are defined upstream; see the [Compatibility Policy](docs/reference/immich-go-compatibility.md) for version tracking and how to report CLI-specific issues.

## Contributing

Contributions of bug reports, documentation, and pull requests are welcome.

1. Read [CONTRIBUTING.md](CONTRIBUTING.md) and the [Architecture Guide](docs/developer-guide/architecture.md)
2. Branch from and open pull requests against **`master`**
3. Follow [Conventional Commits](https://www.conventionalcommits.org/) (`feat:`, `fix:`, `docs:`, `chore:`) for Release Please

```bash
uv sync --dev
uv run pytest
```

## Support

If Immich-Go GUI saves you time migrating or managing your photo library, you can support ongoing maintenance, cross-platform testing, and CLI parity updates through GitHub Sponsors or Buy Me a Coffee. For help and issue reporting, visit the [Support page](https://shitan198u.github.io/immich-go-gui/support/).

<p>
  <a href="https://github.com/sponsors/shitan198u"><img src="https://img.shields.io/badge/GitHub%20Sponsors-Support%20Development-C84020?style=flat-square&logo=githubsponsors&logoColor=white&labelColor=151A1E" alt="Sponsor on GitHub"></a>
  <a href="https://www.buymeacoffee.com/shivashitan"><img src="https://img.shields.io/badge/Buy%20Me%20a%20Coffee-One--time%20Contribution-E5C07B?style=flat-square&logo=buymeacoffee&logoColor=151A1E&labelColor=151A1E" alt="Buy Me a Coffee"></a>
</p>

## License

Licensed under the [MIT License](LICENSE.txt). Independent front-end for [immich-go](https://github.com/simulot/immich-go) and [Immich](https://immich.app/).
