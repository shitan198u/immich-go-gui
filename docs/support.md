---
title: Support
description: Get help, report bugs, request features, and support the development of Immich-Go GUI.
hide:
  - navigation
---

# Support

Immich-Go GUI is an independent, MIT-licensed desktop front-end for `immich-go`. Use the channels below to troubleshoot issues, report bugs, request features, or support ongoing maintenance.

## Help & Issue Reporting

<div class="igg-support-grid" markdown>

<div class="igg-support-card" markdown>
<span class="igg-support-card__kicker">docs · self-service</span>

### Troubleshooting & FAQ

Most connection, keyring, and packaging questions are already documented.

- [Troubleshooting Guide](user-guide/troubleshooting.md) — errors, SSL, keyring & runs
- [FAQ](user-guide/faq.md) — upload, archive & workflow answers
- [Platform Notes](user-guide/platform-notes.md) — Windows, macOS & Linux setup
- [Security & Privacy](user-guide/security-and-privacy.md) — key storage & redaction
</div>

<div class="igg-support-card" markdown>
<span class="igg-support-card__kicker">github · issue tracker</span>

### Bugs & Feature Requests

Search existing issues first, then open a report with the matching template.

- **Bug reports** — crashes, UI glitches, or installer issues
- **Feature requests** — workflows or new CLI flag parity
- **Upstream CLI** — see the routing table below

<div class="igg-support-card__actions" markdown>
[Open an Issue](https://github.com/shitan198u/immich-go-gui/issues/new/choose){ .md-button .md-button--primary }
[Browse Issues](https://github.com/shitan198u/immich-go-gui/issues){ .md-button }
</div>
</div>

</div>

## Support Development

If Immich-Go GUI saves you time migrating or backing up your photo library, you can support maintenance, testing across Windows/macOS/Linux, and ongoing CLI parity updates.

<div class="igg-support-grid" markdown>

<div class="igg-support-card igg-support-card--accent" markdown>
<span class="igg-support-card__kicker">recurring · github sponsors</span>

### GitHub Sponsors

Monthly or one-time sponsorship directly through GitHub with zero platform fees on personal accounts.

<div class="igg-support-card__actions" markdown>
[Sponsor on GitHub](https://github.com/sponsors/shitan198u){ .md-button .md-button--primary }
</div>
</div>

<div class="igg-support-card" markdown>
<span class="igg-support-card__kicker">one-time · coffee</span>

### Buy Me a Coffee

Support the project with a quick one-time contribution without needing a GitHub account.

<div class="igg-support-card__actions" markdown>
[Buy Me a Coffee](https://www.buymeacoffee.com/shivashitan){ .md-button }
</div>
</div>

</div>

### Other Ways to Help

You can also support the project through feedback and contributions:

- **Star the repository** on [GitHub](https://github.com/shitan198u/immich-go-gui) so other Immich users can discover it.
- **Report reproducible bugs** or edge cases on Windows, macOS, and Linux.
- **Improve documentation or code** — see the [Contributing Guide](CONTRIBUTING.md) for local setup and PR conventions.

## Where to File an Issue

Immich-Go GUI wraps the separate `immich-go` command-line binary. Filing your report in the right repository leads to a faster answer:

| Issue Type | Repository |
|------------|------------|
| GUI layout, tabs, profiles, Backup Monitor, keyring, installers, or PTY display | [shitan198u/immich-go-gui](https://github.com/shitan198u/immich-go-gui/issues){ .igg-nowrap } |
| Upload semantics, metadata/sidecar parsing, server API errors, or CLI flag behavior | [simulot/immich-go](https://github.com/simulot/immich-go/issues){ .igg-nowrap } |
| Immich server setup, storage, mobile apps, or server-side bugs | [immich-app/immich](https://github.com/immich-app/immich/issues){ .igg-nowrap } |

## Before You Open a Bug Report

Include the details below so maintainers can reproduce the issue quickly:

1. **Operating system & architecture** (e.g., Windows 11 x64, macOS arm64, Ubuntu 24.04 x64) and install method (Setup.exe, DMG, AppImage, Flatpak, `.deb`, `.rpm`, or from source).
2. **Versions** of both Immich-Go GUI (**Help → About Immich-Go GUI** or **Configuration → Binary & Updates → Application → Current Version**) and the `immich-go` binary.
3. **Workflow tab & command preview** — copy the masked preview from the Confirm Execution dialog.
4. **Redacted error output** — confirm API keys, tokens, and private hostnames are removed before posting. See [Security & Privacy](user-guide/security-and-privacy.md) for how transcript redaction works.

!!! warning "Never share API keys or raw secrets"
    Do not paste unredacted `IMMICH_GO_API_KEY`, `IMMICH_GO_FROM_API_KEY`, or admin API keys into public GitHub issues. Command previews and saved run transcripts redact secrets automatically, but always double-check pasted output.
