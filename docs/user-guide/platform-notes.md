# Platform Notes

Install and runtime quirks by operating system. For a general first-run walkthrough, see [Getting Started](getting-started.md).

## Artifact Names

Release assets follow:

```text
Immich-Go-GUI-{VERSION}-{OS}-{ARCH}.{ext}
```

| Platform | Files |
|----------|-------|
| Windows | `…-Windows-x86_64-Setup.exe`, `…-Windows-x86_64-Portable.zip` |
| macOS | `…-macOS-arm64.dmg` (Apple Silicon) |
| Linux | `…-x86_64.AppImage`, `…-x86_64.AppImage.zsync`, `…-Linux-x86_64.flatpak`, `…-Linux-x86_64.deb`, `…-Linux-x86_64.rpm`, `…-Linux-x86_64-Portable.tar.gz` |

Download only from the official [Releases page](https://github.com/shitan198u/immich-go-gui/releases/latest).

---

## Windows

### Installer vs portable

| Package | Best for |
|---------|----------|
| **Setup.exe** | Normal desktop install with Start Menu entry |
| **Portable.zip** | USB / no-admin / side-by-side versions |

Extract the portable zip and run `Immich-Go-GUI.exe` inside.

### SmartScreen / antivirus

Unsigned Nuitka builds often trigger SmartScreen or Defender heuristics (`Wacatac`, etc.). This is a known false-positive class for many Python-to-native apps.

**Safer workflow:**

1. Confirm the release tag and publisher on GitHub
2. Unblock the file if Windows marked it (Properties > Unblock)
3. Or run from source with `uv` if your environment blocks unsigned binaries

See [Troubleshooting](troubleshooting.md#windows-antivirus-false-positives).

### Embedded Execution & History

- Commands run directly inside the app's **Runs** view via ConPTY (no external `cmd.exe` popup required)
- Cancelling a run terminates its process tree cleanly via a Windows Job Object

### Paths

Config: `%APPDATA%\immich-go-gui\`
immich-go binary: `%USERPROFILE%\.immich-go-gui\bin\`

---

## macOS

### Opening the DMG

1. Open the `.dmg`
2. Drag the app to Applications (or run in place)
3. On first launch, if Gatekeeper blocks it: **System Settings > Privacy & Security > Open Anyway**, or right-click and select **Open**

### Embedded Execution

Runs inside the app's **Runs** view using an embedded PTY — no Terminal.app Automation permission is needed.

### Paths

Config: `~/Library/Application Support/immich-go-gui/`
immich-go binary: `~/.immich-go-gui/bin/`

### Architecture note

macOS release `.dmg` artifacts target **Apple Silicon (`arm64`)**. Intel Mac (`x86_64`) users should run from source on **macOS 14 or newer** (the locked `PySide6` macOS wheels require macOS 14+).

---

## Linux

### AppImage (recommended for most desktops)

```bash
chmod +x Immich-Go-GUI-*-x86_64.AppImage
./Immich-Go-GUI-*-x86_64.AppImage
```

If your system mounts AppImages via FUSE and launch fails, install FUSE support for your distro, or extract with:

```bash
./Immich-Go-GUI-*-x86_64.AppImage --appimage-extract
./squashfs-root/AppRun
```

#### In-place updates

AppImages built from `v1.8.0` onward embed update information (`gh-releases-zsync|…`), so **Check for Updates** (Settings → Config → Binary & Updates, or File → Check for Application Updates…) offers **Download & Update**. The updater downloads only the changed blocks from the latest release's `.zsync` file via `appimageupdatetool`, verifies the staged file against the release's checksum manifest, replaces the AppImage in place, and offers to restart. If the delta update is unavailable (older AppImage, offline tool download, or checksum problem), it falls back to a full download verified against the release's `*-linux-SHA256SUMS.txt` manifest; any checksum mismatch aborts and leaves the running install untouched.

Requirements: the AppImage must be launched normally (not via `--appimage-extract-and-run` or `--appimage-extract`, which run from a mount/extracted tree with no host file to replace) and its folder must be writable. Otherwise the dialog falls back to **Open Download Page** for a manual download. `v1.8.0` is the first release with embedded update info and a `.zsync` asset; earlier AppImages update via the full-download fallback.

### DEB / RPM

```bash
# Debian / Ubuntu
sudo apt install ./Immich-Go-GUI-*-Linux-x86_64.deb

# Fedora / RHEL-like
sudo rpm -i Immich-Go-GUI-*-Linux-x86_64.rpm
```

A desktop entry is included via packaging metadata (`immich-go-gui.desktop`).

### Flatpak bundle

```bash
flatpak install --user ./Immich-Go-GUI-*-Linux-x86_64.flatpak
flatpak run io.github.shitan198u.immich-go-gui
```

The Flatpak bundle uses `org.freedesktop.Platform` `26.08`, embeds the Alacritty PTY in the Runs view (no external terminal), and grants network access, Wayland with `fallback-x11` display access, DRI GPU rendering, Secret Service keyring access, system tray access (`org.kde.StatusNotifierWatcher`), desktop notifications (`org.freedesktop.Notifications`), and read/write access to your Home folder (`--filesystem=home`) so user uploads/archives in Home work smoothly. Inside Flatpak, all application state stays inside `~/.var/app/io.github.shitan198u.immich-go-gui/`: settings, profiles, and fallback secrets are stored under `~/.var/app/io.github.shitan198u.immich-go-gui/config/immich-go-gui/`, while managed `immich-go` binaries are stored under `~/.var/app/io.github.shitan198u.immich-go-gui/data/immich-go-gui/bin/`.

External/NAS drives (`/mnt`, `/media`, `/run/media`) work via the **Browse** portal dialog. For typed, globbed, or monitored external paths, grant access via Flatseal or `flatpak override`:

```bash
# Read-only access for upload source folders:
flatpak override --user --filesystem=/mnt/your-drive:ro io.github.shitan198u.immich-go-gui

# Read-write access for writable Archive destination folders:
flatpak override --user --filesystem=/mnt/your-drive io.github.shitan198u.immich-go-gui
```

Inside Flatpak, the sandbox has no `nmcli` or `iwconfig`, so the Monitor's **Only specific Wi-Fi** policy cannot read the SSID. The periodic network check (every 60 seconds) then reports the SSID as unknown and pauses uploads, but this is not continuous: a scheduled run can start before the first check, and starting a run (including **Run Now**) clears the pause until the next network check. Process-list activity detection also only sees processes inside the sandbox, not host applications.

### Portable tarball

```bash
tar -xzf Immich-Go-GUI-*-Linux-x86_64-Portable.tar.gz
cd <extracted-dir>
./Immich-Go-GUI
```

### Embedded Terminal (`Runs` View)

Interactive workflows (`Upload`, `Archive`, and `Stack`) run inside the built-in Alacritty-backed `Runs` terminal view across Linux, Windows, and macOS — no separate external terminal emulator needs to be installed.

### Keyring on headless / minimal desktops

API keys need a Secret Service provider for keyring mode:

- GNOME Keyring
- KWallet
- Other `libsecret` backends

If none is available, the GUI may fall back to `secrets.toml`. See [Security & Privacy](security-and-privacy.md).

### Wayland drag-and-drop

Some compositors restrict DnD into Qt apps. Use the file picker buttons if drops do not populate path fields.

### Paths

Config: `~/.config/immich-go-gui/` (or `$XDG_CONFIG_HOME/immich-go-gui/`)
immich-go binary: `~/.immich-go-gui/bin/`

---

## Running from Source (All Platforms)

```bash
git clone https://github.com/shitan198u/immich-go-gui.git
cd immich-go-gui
uv sync --dev
uv run app.py
```

Requires **Python 3.13** and [uv](https://docs.astral.sh/uv/).

## Environment Overrides

| Variable | Effect |
|----------|--------|
| `IMMICH_GO_GUI_CONFIG` | Absolute path to a specific `config.toml` |

Useful for portable setups or parallel profiles outside the default OS path.

## Related

- [Getting Started](getting-started.md)
- [Configuration](configuration.md)
- [Troubleshooting](troubleshooting.md)
- [FAQ](faq.md)
