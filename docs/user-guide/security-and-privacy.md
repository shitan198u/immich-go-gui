# Security & Privacy

Immich-Go GUI is designed so credentials never need to live in shell history, process argv listings, or committed config files.

## Threat Model (Practical)

| Risk | How the GUI mitigates it |
|------|--------------------------|
| API keys in config files | Stored in OS keyring by default |
| Keys visible in command preview | Masked as `***` |
| Keys in `ps` / Task Manager argv | Passed via environment variables, not `--api-key` flags |
| Keys written to disk scripts or run logs | Env is set strictly in-memory; saved run logs are secret-redacted |
| Accidental TLS intercept on self-hosted setups | Optional skip-SSL with **visible warning banners** |
| Concurrent overlapping jobs | Single active `RunController` guards against overlapping manual runs |

This is **not** a formal audit. Treat it as an engineering design summary.

## Credential Lifecycle

```text
You paste API key
        │
        ▼
 OS keyring (preferred)
   or secrets.toml fallback
        │
        ▼
 GUI loads key into memory for the active profile
        │
        ▼
 build_environment() injects IMMICH_GO_* vars
        │
        ▼
 Embedded Runs PTY process inherits scrubbed in-memory env
        │
        ▼
 immich-go authenticates to Immich
```

### Storage backends

1. **OS keyring (default)** — service name `immich-go-gui`, keys like `default:api_key`
2. **File fallback** — `profiles/{name}/secrets.toml` when keyring is missing or fails

Prefer fixing keyring on Linux (GNOME Keyring / KWallet) over leaving keys on disk.

## What Goes Through Environment Variables

Server URLs and API keys for server-required tabs are injected as `IMMICH_GO_*` variables. Full map: [Environment Variables](../reference/environment-variables.md).

**Never** put real keys into issues, screenshots of unmasked previews, or shared logs.

### In-memory PTY environment & log redaction

On Linux, macOS, and Windows, `core/run_engine.py` passes credentials strictly in memory via `prepare_pty_environment()` directly to the embedded `alacritty_pty` child process — no temporary `env.sh` or `run.sh` scripts are ever written to disk. Before persisting run transcripts under `profiles/{name}/runs/`, `redact_secrets()` replaces any injected secret values with `***REDACTED***`.

## What Still Appears on the Command Line

Non-secret flags and paths appear in argv (and therefore in the preview), for example:

- Source / destination paths
- `--server` for destination server (URL only — not the API key)
- Filters, dry-run, stacking options

Paths can still be sensitive (home directory layout, album names). Share previews carefully.

## SSL Verification

| Setting | When to use |
|---------|-------------|
| **Skip SSL verification off** (default) | Production, public HTTPS, valid certs |
| **Skip SSL verification on** | Local lab / self-signed only |

!!! danger "SSL Verification Warning"
    When **Skip SSL verification** is enabled:

    - The Config tab shows a prominent warning banner.
    - Command plans add a warning indicator before execution.
    - Traffic can be inspected by any device on the network path — only use this in trusted local lab environments.

## Admin API Key

The optional Admin API key is stored like the user key. It is required only for operations that pause Immich background jobs. Without it, the GUI disables job pausing rather than sending a request that would fail with `403`.

## Profiles Isolate Secrets

Each profile has its own keyring entries and config. Switching profiles reloads credentials so you do not accidentally upload home photos to a work server (or the reverse).

## What the App Does *Not* Do

- Does not phone home except for:
  - Immich server checks you initiate
  - GitHub Releases API checks when checking for GUI or `immich-go` updates
  - GitHub Releases downloads when installing/updating `immich-go`, downloading `appimageupdatetool`, or self-updating the AppImage. Downloads made by the app are restricted to HTTPS GitHub hosts, capped at 512 MiB, and SHA-256 verified (release manifests for `immich-go` and the AppImage; a digest pinned in the app for `appimageupdatetool`). Delta requests are made by `appimageupdatetool`, outside the app's host and size limits; the app verifies the staged result against the release manifest before replacing the AppImage.
- Hardens local & network handling with DNS-pinned SSRF/redirect guards, credential redaction (including proxy URLs), private `0600` fallback `secrets.toml` and monitor logs, and symlink/FIFO refusal on sensitive file operations
- Does not upload your media itself — immich-go does, to **your** Immich server
- Does not access Immich's database directly — all server operations go through the Immich API via `immich-go` (the GUI itself only calls `{server}/api/server/about` for Test Connection and pre-flight checks)
- Does not store photo contents in the config directory
- Does not share telemetry

## Hardening Checklist

- [ ] Use HTTPS with a valid certificate on Immich
- [ ] Prefer keyring over `secrets.toml`
- [ ] Use separate profiles for separate servers
- [ ] Leave Skip SSL off outside trusted lab networks
- [ ] Keep immich-go on the tested version from the Config tab
- [ ] Download GUI binaries only from official [GitHub Releases](https://github.com/shitan198u/immich-go-gui/releases)
- [ ] Never paste live API keys into GitHub issues

## Developer Pointers

Security-sensitive code lives in:

| Area | Module |
|------|--------|
| Secret storage | `core/config_manager.py` (`SecretStore`) |
| Env injection | `core/command_builder.py` (`build_environment`) |
| Preview redaction | `mask_command_for_display()` |
| Embedded PTY launch & log redaction | `core/run_engine.py`, `core/run_history.py` |
| Connection checks | `core/network.py` |

Architecture overview: [Architecture — Security Model](../developer-guide/architecture.md#security-model).
