# Config Schema

Immich-Go GUI stores configuration in TOML files. API keys are stored in the OS keyring by default, not in these files.

## Directory Layout

```text
{config_dir}/
├── profiles.toml              # Profile index
├── logs/                      # Rotating GUI log (immich-go-gui.log)
└── profiles/
    └── {profile_name}/
        ├── config.toml        # Configuration-page settings only
        ├── secrets.toml       # Plaintext secrets (fallback only)
        └── runs/              # Per-profile run history & redacted logs
            ├── history.toml   # Up to 50 recent runs (schema_version = 1)
            └── {run_id}.log   # 0600 secret-redacted PTY output logs
```

## Config Directory Paths

| Platform | Default path |
|----------|--------------|
| Linux | `~/.config/immich-go-gui/` |
| Linux (XDG) | `$XDG_CONFIG_HOME/immich-go-gui/` |
| macOS | `~/Library/Application Support/immich-go-gui/` |
| Windows | `%APPDATA%\immich-go-gui\` |

### Environment Override

| Variable | Effect |
|----------|--------|
| `IMMICH_GO_GUI_CONFIG` | Path to a specific `config.toml` file. Config directory is derived from the file's parent. |

## profiles.toml

Profile index file at `{config_dir}/profiles.toml`:

```toml
schema_version = 1
active_profile = "default"

[[profiles]]
name = "default"
created_at = "2026-01-01T00:00:00+00:00"
```

## config.toml Schema

Current schema version: **3**

```toml
schema_version = 3

[general]
theme = "system"                    # "system" | "light" | "dark"
advanced_mode = false
allow_untested_updates = false

[server]
url = "https://immich.example.com"
skip_ssl = false
client_timeout_minutes = 60

[secrets]
provider = "keyring"                # "keyring" | "config"
```

Workflow tab field values are **session-only** and are not written to `config.toml`.

### Section Reference

| Section | Field | Type | Default | Description |
|---------|-------|------|---------|-------------|
| `general` | `theme` | string | `"system"` | UI theme |
| `general` | `advanced_mode` | bool | `false` | Show advanced flag rows |
| `general` | `allow_untested_updates` | bool | `false` | Allow immich-go versions outside tested range |
| `server` | `url` | string | `""` | Immich server base URL |
| `server` | `skip_ssl` | bool | `false` | Skip TLS verification |
| `server` | `client_timeout_minutes` | int | `60` | Global HTTP timeout (minutes) for server-connected commands |
| `secrets` | `provider` | string | `"keyring"` | Secret storage backend |

### Schema v2 → v3 migration

On load, legacy `form_state` and `general.preferred_terminal` are ignored/discarded (commands run in the embedded **Runs** PTY view). If a v2 config had an **enabled** per-tab `client-timeout` advanced flag, that value is migrated into `server.client_timeout_minutes`.

## secrets.toml (Fallback)

Used when keyring is unavailable and `secrets.provider = "config"`:

```toml
api_key = "your-api-key"
admin_api_key = "optional-admin-key"
```

Prefer keyring storage. Plaintext secrets are a fallback only.

## Keyring Storage

Service name: `immich-go-gui`

User key format: `{profile_name}:{key}` (e.g. `default:api_key`)

Legacy key `immich_api_key` is migrated non-destructively to `default:api_key`.

## Binary Storage

Separate from config directory:

| Path | Contents |
|------|----------|
| `~/.immich-go-gui/bin/` | Downloaded immich-go binary |
| `~/.immich-go-gui/bin/metadata.json` | Version and download metadata |

## Qt Settings (Legacy)

Theme and legacy API key may exist in `QSettings("Shitan198u", "ImmichGoGUI")`. API keys are migrated to keyring on first read.

## Run History & Logs

Per-profile run metadata lives in `{config_dir}/profiles/{profile_name}/runs/history.toml` alongside `0600` secret-redacted `{run_id}.log` files (capped at 50 entries by default; older logs are pruned automatically):

```toml
schema_version = 1

[[runs]]
run_id = "abc1234567"
profile_name = "default"
tab_key = "upload-folder"
dry_run = false
status = "succeeded"            # "running" | "succeeded" | "failed" | "cancelled" | "interrupted"
display_command = "immich-go upload from-folder /photos"
started_at = "2026-01-01T00:00:00+00:00"
finished_at = "2026-01-01T00:01:05+00:00"
duration_seconds = 65.0
exit_code = 0
log_path = "/path/to/profiles/default/runs/abc1234567.log"
owner_pid = 12345
```

Any stale `running` record whose `owner_pid` has exited is reconciled to `interrupted` when the app starts or switches to that profile.

## Related

- [Profiles](../user-guide/profiles.md)
- [Environment Variables](environment-variables.md)
