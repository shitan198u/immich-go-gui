# Architecture

Immich-Go GUI is a desktop application with a deliberate separation between Qt UI code and testable business logic.

## High-Level Overview

```mermaid
flowchart TB
    classDef userStyle fill:#6366f1,stroke:#4338ca,color:#fff,stroke-width:2px
    classDef uiStyle fill:#0ea5e9,stroke:#0369a1,color:#fff,stroke-width:2px
    classDef coreStyle fill:#8b5cf6,stroke:#6d28d9,color:#fff,stroke-width:2px
    classDef runStyle fill:#f59e0b,stroke:#b45309,color:#fff,stroke-width:2px
    classDef extStyle fill:#10b981,stroke:#047857,color:#fff,stroke-width:2px

    User([User]):::userStyle

    subgraph UI["UI Layer — app.py / gui/ / theme.py"]
        direction LR
        AppPy[app.py<br/>Thin entrypoint ~130 LOC]:::uiStyle
        GuiPkg[gui/<br/>MainWindow · Mixins · Tabs · Widgets]:::uiStyle
        ThemePy[theme.py<br/>Palette · Icons]:::uiStyle
    end

    subgraph Core["core/ — Qt-free business logic"]
        direction LR
        Builder[command_builder<br/>CommandPlan]:::coreStyle
        Validator[validation]:::coreStyle
        Config[config_manager<br/>TOML + keyring]:::coreStyle
        BinMgr[binary_manager<br/>GitHub Releases]:::coreStyle
        RunEngine[run_engine<br/>alacritty_pty + PTY]:::runStyle
        RunHist[run_history<br/>logs + history]:::coreStyle
    end

    subgraph Ext["External"]
        direction LR
        ImmichGo[immich-go CLI]:::extStyle
        ImmichAPI[(Immich Server)]:::extStyle
        GitHub[(GitHub Releases)]:::extStyle
    end

    User -->|interact| GuiPkg
    AppPy --> GuiPkg
    GuiPkg --> ThemePy
    GuiPkg --> Builder
    Builder --> Validator
    GuiPkg --> Config
    GuiPkg --> BinMgr
    Builder -->|argv + env| RunEngine
    RunEngine -->|in-app PTY child| ImmichGo
    RunEngine -->|redacted transcripts| RunHist
    BinMgr -->|download / verify SHA256| GitHub
    Config -->|pre-flight ping| ImmichAPI
    ImmichGo -->|upload / archive / stack| ImmichAPI
```

## High-Level Structure

```text
immich-go-gui/
├── app.py                 # Entrypoint (~600 lines) + --self-test / --smoke-test-* CLI handlers
├── theme.py               # Theming: Fusion style, palettes, SVG icons
├── gui/                   # PySide6 desktop GUI package
│   ├── main_window.py     # ImmichGoGUI QMainWindow composition
│   ├── browse_dialogs.py  # File/directory chooser dialog helpers
│   ├── widgets/           # Custom Qt widgets package
│   │   ├── droppable.py   # DroppableLineEdit, DroppablePlainTextEdit
│   │   ├── status_card.py # Live status summary card
│   │   ├── navigation.py  # NavItem sidebar navigation
│   │   ├── terminal_canvas.py # Embedded Alacritty QPainter PTY canvas
│   │   ├── activity_feed.py # Live monitor upload/activity feed
│   │   └── ...            # cards, base_page, advanced_flag_row, etc.
│   ├── mixins/            # Focused QMainWindow mixins
│   │   ├── layout.py      # Main layout & tab assembly
│   │   ├── form_helpers.py# Inline field errors & helper controls
│   │   ├── form_state.py  # Runtime state collection for command building
│   │   ├── app_update.py  # GUI release check UI
│   │   ├── execution.py   # Command building & terminal execution
│   │   ├── confirm_dialog.py # Run confirmation dialog
│   │   ├── persistence.py # TOML config & secret store persistence
│   │   ├── monitor_mixin.py # Monitor orchestration (watcher, scheduler, runner)
│   │   ├── profiles_ui.py # Profile switcher menu & dialogs
│   │   ├── status.py      # Debounced status updates & light validation
│   │   ├── binary_ui.py   # Binary download & version management UI
│   │   ├── connection.py  # Connection test preflight UI
│   │   ├── diagnostics.py # System diagnostics & log export
│   │   ├── menu.py        # Top bar & context menus
│   │   └── theme_mixin.py # Dynamic theme switching
│   ├── tabs/              # Tab builder modules
│   │   ├── config_tab.py  # Server & credentials configuration tab
│   │   ├── monitor_tab.py # Backup monitor tab (watched folders, schedule, network)
│   │   ├── runs_tab.py    # Embedded Runs terminal, completion banner & history
│   │   ├── stack_tab.py   # Photo stacking subcommand tab
│   │   ├── upload/        # Upload subcommand tabs (folder, GP, icloud, picasa, immich)
│   │   └── archive/       # Archive subcommand tabs (folder, GP, icloud, picasa, immich)
│   ├── tray.py            # System tray (status, balloon notifications, minim-to-tray)
├── core/                  # Qt-free business logic (testable without GUI)
│   ├── flags.toml         # Single source of truth for tabs + flags
│   ├── flag_registry.py   # Loads flags.toml → REGISTRY singleton
│   ├── models.py          # Dataclasses / enums
│   ├── cli_schema.py      # Thin shim: TAB_COMMANDS, TAB_ALLOWED_FLAGS, etc.
│   ├── advanced_flags.py  # Thin shim over registry advanced defs
│   ├── command_builder.py # state dict produces a CommandPlan
│   ├── config_manager.py  # TOML + keyring secrets
│   ├── profile_manager.py # Multi-profile index
│   ├── binary_manager.py  # immich-go download / versions
│   ├── network.py         # Pre-flight Immich checks
│   ├── run_engine.py      # Embedded alacritty_pty run controller & env prep
│   ├── run_history.py     # Per-profile run history & secret-free logs
│   ├── validation.py
│   ├── cli_help.py / cli_contract.py
│   ├── monitor_config.py  # Monitor settings model + persistence
│   ├── monitor_state.py   # Per-folder upload state + persistence
│   ├── folder_watcher.py  # Real-time (watchdog) folder watching + debounce
│   ├── folder_runner.py   # Hidden headless immich-go upload runner
│   ├── folder_filters.py  # File filtering & path-containment helpers
│   ├── activity_monitor.py# Activity-based auto-pause detection
│   ├── network_awareness.py # Metered/SSID/offline detection & policy
│   └── __init__.py        # Public re-exports
<<<<<<< HEAD
├── tests/                 # Focused Pytest modules (33 modules, ~599 tests)
=======
├── tests/                 # Focused Pytest modules (33 modules, ~586 tests)
>>>>>>> 35d3904 (feat(packaging): build and verify official Flatpak bundle)
├── scripts/               # CLI help capture, sync checks, packaged Linux verifier, review bundles
├── docs/                  # User + developer + reference docs
├── packaging/             # Linux nfpm + Windows Inno Setup
└── assets/icons/          # Sidebar SVG icons
```

## Layer Responsibilities

| Layer | Files | Responsibility |
|-------|-------|----------------|
| **Entrypoint** | `app.py` | App startup, exception hook, CLI smoke flags (`--self-test`, `--smoke-test-gui`, `--smoke-test-terminal`) |
| **UI** | `gui/`, `theme.py` | Window management, tab builders, mixins, widgets, visual feedback |
| **Core** | `core/*.py` | CLI schema, command building, config, binary mgmt, PTY run engine/history, monitor logic |
| **External** | immich-go CLI, Immich API, GitHub Releases | Runtime dependencies |

The `core/` package MUST NOT import PySide6 or Qt. All network, file I/O, subprocess, and keyring operations live here so unit tests can run headlessly.

## Data Flow

```mermaid
flowchart LR
    WidgetState[collect_form_state<br/>runtime only] --> Build[build_plan_from_state<br/>validates + builds]
    Build --> Plan[CommandPlan<br/>argv · env · warnings]
    Plan --> Mask[mask_command_for_display]
    Mask --> Preview[Preview pane]
    Plan --> Launch[run_engine]
    Launch --> Terminal[Embedded Alacritty PTY<br/>in-memory env + argv]
```

### Typical Run Sequence

```mermaid
sequenceDiagram

participant User
participant GUI
participant Builder
participant Process
participant Immich

User->>GUI: Configure Import

GUI->>Builder: Build Command

Builder-->>GUI: Generated Command

User->>GUI: Start

GUI->>Process: Launch in Runs PTY

Process->>Immich: Execute immich-go

Immich-->>Process: Progress

Process-->>GUI: Live Canvas + History

GUI-->>User: Status Updates
```

1. User fills form fields on a workflow tab in `gui/`.
2. `build_plan_from_state()` in `core/command_builder.py` validates input and produces a `CommandPlan` (argv + env + masked display).
3. Pre-flight check calls `core/network.py` for server-required tabs.
4. `core/run_engine.py` (`RunController.start`) spawns `immich-go` directly inside an in-app `alacritty_pty` PTY with scrubbed in-memory environment variables and switches to the `Runs` page.
5. Output renders live via `gui/widgets/terminal_canvas.py`; completion writes a secret-redacted `.log` via `core/run_history.py` and displays a summary banner.

## CLI Parity Model

The GUI maintains **11/11 parity** with immich-go subcommands:

- 5 upload tabs
- 5 archive tabs
- 1 stack tab

Each tab maps to a fixed command token list in `core/cli_schema.py` (`TAB_COMMANDS`). Allowed flags per tab are defined in `core/flags.toml` and loaded via `core/flag_registry.py` (`TAB_ALLOWED_FLAGS` is a shim export). Validated at build time.

### Serverless Tab Rule

These archive tabs are classified as `SERVERLESS_TABS`:

- `archive-folder`, `archive-gp`, `archive-icloud`, `archive-picasa`

They must **never** emit `--server`, `--api-key`, or `--client-timeout` flags.

## Security Model

| Concern | Implementation |
|---------|----------------|
| Secret storage | OS keyring via `keyring` library; scoped per profile |
| Secret delivery | Environment variables in `subprocess.Popen` env dict — never argv |
| Disk scripts | Launch scripts must NOT write secrets to shell files |
| Preview redaction | `mask_command_for_display()` masks `--api-key`, `--from-api-key`, etc. |
| SSL bypass | Inline warning banner when `--skip-verify-ssl` is enabled |

See [Environment Variables](../reference/environment-variables.md) for the env var map.

## Configuration Persistence

- Per-profile TOML files via `core/config_manager.py` and `core/profile_manager.py` (schema v3)
- **Persisted:** Configuration-tab fields only (server URL, timeout, theme, advanced card, etc.)
- **Session-only:** Workflow tab widgets and per-tab advanced rows (`collect_form_state()` at run time; not written to disk)
- Legacy QSettings and v2 `form_state` migration handled on startup

## Embedded Run & History Lifecycle

Manual commands run directly inside `RunsPage` (`TerminalCanvas` + `core/run_engine.RunController`) using an embedded `alacritty_pty.PtySession`:

- **POSIX & Windows:** `alacritty_pty` isolates environment variables strictly in memory, strips `GITHUB_TOKEN`/`GH_TOKEN` and AppImage `LD_LIBRARY_PATH` overrides, and manages child process groups (POSIX) or Job Objects (Windows) for deterministic cancellation.
- **History & Recovery:** Active and finished runs persist per profile under `runs/history.toml` and `0600` `.log` files (`core/run_history.py`); stale `running` entries whose owning GUI PID has exited are reconciled to `interrupted` at startup.

## Monitor (Backup) Subsystem

```mermaid
flowchart LR
    Watcher[folder_watcher<br/>watchdog + debounce] --> Mixin[monitor_mixin<br/>orchestrator]
    Scheduler[QTimer 30s<br/>weekly / monthly due] --> Mixin
    Network[network_awareness<br/>offline / metered / SSID] --> Mixin
    Activity[activity_monitor<br/>gaming / fullscreen] --> Mixin
    Mixin --> Runner[folder_runner<br/>hidden upload <br/>--no-ui subprocess]
    Runner --> Immich[(Immich)]
    State[monitor_state<br/>last success / retries] --> Mixin
```

The Monitor tab is orchestrated by `gui/mixins/monitor_mixin.py` (`MonitorMixin`) and driven entirely by Qt-free `core/` modules:

- `core/folder_watcher.py` — real-time recursive watching via `watchdog`, batching file changes through a debounce queue.
- `core/scheduler` state in the mixin — a 30 s `QTimer` fires each weekly/monthly occurrence exactly once (persisted markers in `monitor_state.json`).
- `core/activity_monitor.py` — auto-pause on monitored processes, CPU/GPU thresholds, or a fullscreen foreground window, with grace periods.
- `core/network_awareness.py` — offline / metered / SSID checks that pause or resume uploads.
- `core/folder_runner.py` — launches immich-go as a **hidden** subprocess (`CREATE_NO_WINDOW`, `--no-ui` inserted before any positional arg) and captures piped stdout/stderr.
- `core/monitor_config.py` / `core/monitor_state.py` — per-profile persistence (`monitor_config.json`, `monitor_state.json`), JSON written atomically.
- `core/folder_filters.py` — shared `should_skip_file()` filtering and boundary-safe path containment used by both the watcher and the runner.

Monitor runs always reuse the normal flag registry: `folder_runner._build_upload_plan()` calls `build_plan_from_state()` with the `upload-folder` schema plus the Monitor tab's advanced flags, so secret delivery (env vars) and validation behave identically to a manual Upload run. Upload logs land in `{config_dir}/logs/upload-{timestamp}-{folder}.log`.

## Entry Point

```python
# app.py
if __name__ == "__main__":
    app = QApplication(sys.argv)
    set_fusion_style()
    window = ImmichGoGUI()
    window.show()
    sys.exit(app.exec())
```

Run with: `uv run app.py`

## Further Reading

- [Core Modules](core-modules.md) — Detailed module reference
- [Adding Tabs and Flags](adding-tabs-and-flags.md) — Extension guide
- [Testing](testing.md) — Test infrastructure
