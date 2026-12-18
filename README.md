# Task Manager for Linux

A Windows 11-style Task Manager for Linux built with **PySide6 (Qt 6)** and **psutil**.

Monitor processes, CPU/memory/disk/network/GPU performance, app history, startup applications, logged-in users, process details, and systemd services from one clean desktop application — with native desktop integration, safety confirmations, and customizable themes.

## Features

| Page | Description |
|---|---|
| **Processes** | Grouped view of running apps, background processes, and system processes with live CPU, memory, disk, network, and GPU usage. Right-click to **End task**, **End process tree**, **Kill**, **Suspend / Resume**, **Set priority**, **Efficiency mode**, **Open file location**, or view **Properties**. |
| **Performance** | Live graphs for CPU (overall or per core), memory, swap, each disk, each network adapter, and NVIDIA GPUs (utilization, VRAM, temperature, power), plus uptime, speeds, and counts. |
| **App history** | Tracks cumulative CPU time, disk I/O, and network usage per application over time. |
| **Startup apps** | Manage XDG autostart entries and systemd user startup services — enable or disable with one click. |
| **Users** | View logged-in sessions and resource usage grouped by user, with the option to sign out other users. |
| **Details** | Flat process table (PID, user, status, priority, threads, command line, and more) with customizable columns. |
| **Services** | Inspect and control system and user `systemd` services (**Start**, **Stop**, **Restart**, and view journal logs). |
| **Settings** | Theme switcher, default start page, real-time update speed (High / Normal / Low / Paused), always-on-top toggle, and shortcut/taskbar setup. |

Additional highlights:
- **Live search bar** (`Ctrl+F`) filters the current page by name, publisher, PID, or command line.
- **Run new task** (`Ctrl+N`) launches programs, files, folders, or URLs (optionally elevated with `pkexec`).
- **Single-instance activation**: pressing `Ctrl+Shift+Esc` or clicking the launcher again brings the existing window to the front.

## Installation

### Quick Install (Any Linux Distribution)

```bash
git clone https://github.com/<your-username>/linux-task-manager.git
cd linux-task-manager
chmod +x install.sh
./install.sh
```

`install.sh` automatically detects your Linux distribution and package manager (`pacman`, `apt`, `dnf`/`yum`, `zypper`, `apk`, `xbps-install`, `eopkg`), installs Python 3 / PySide6 / psutil (or creates an isolated Python virtual environment if your distro repositories do not ship PySide6), installs the `task-manager` command, creates the desktop menu entry, and configures the `Ctrl+Shift+Esc` shortcut where supported (KDE Plasma, GNOME, XFCE).

#### Installer Options

```bash
./install.sh                   # Per-user install (~/.local/share/linux-task-manager & ~/.local/bin/task-manager)
./install.sh --venv            # Per-user install using an isolated Python virtual environment
./install.sh --no-deps         # Skip system package manager calls (use existing Python / venv)
./install.sh --no-shortcut     # Skip setting the Ctrl+Shift+Esc global shortcut
./install.sh --no-pin          # Skip pinning to the taskbar (KDE Plasma)
sudo ./install.sh --system     # System-wide install (/opt/linux-task-manager & /usr/local/bin/task-manager)
./install.sh --uninstall       # Uninstall per-user installation (add --purge to remove config & history)
```

### Run Without Installing

```bash
pip install -r requirements.txt
python3 task_manager.py
```

## Themes

Choose a theme in **Settings → Theme** (changes apply immediately):

| Theme | Look |
|---|---|
| **Default** | Follows your desktop's native Qt theme and colors. |
| **Dark** | Dark charcoal with white text and blue highlights, inspired by Windows 11 dark mode. |
| **Cats** | Cozy cream and caramel palette with a sleeping tabby, a peeking kitten, and subtle paw prints. |

**Custom pictures (Cats theme):** In **Settings**, select **Cats** and click **Import images…** (or drag and drop pictures/GIFs into the list, or drop them into `~/.local/share/TaskManager/themes/cat`). Multiple images cycle automatically every 20 seconds. Uncheck **Play theme animations (GIFs)** to keep images static. All bundled artwork is original.

## Keyboard Shortcuts

| Keys | Action |
|---|---|
| `Ctrl+Shift+Esc` | Open / focus Task Manager globally (KDE Plasma, GNOME, XFCE; configurable in any DE/WM) |
| `Ctrl+N` | Run new task |
| `Ctrl+F` | Focus search box |
| `F5` | Refresh now |
| `Ctrl+1` … `Ctrl+7` | Switch directly to a page |
| `Delete` | End task (selected process) |

## Safety

- **End task** sends `SIGTERM` (clean shutdown); **Kill** sends `SIGKILL` (immediate termination). Confirmation prompts appear before killing, ending a process tree, or touching system/other-user processes.
- Core system processes (PID 1, kernel threads, and Task Manager itself) cannot be terminated, and critical desktop/compositor processes (`plasmashell`, `kwin_wayland`, `gnome-shell`, `Xorg`, `sway`, `hyprland`, etc.) display a warning before action.
- Elevated actions (signaling other users' processes, raising priority, changing system services) use `pkexec` (Polkit) so your normal desktop password dialog is shown.

## CLI Usage

```bash
task-manager                       # Launch Task Manager
task-manager --page performance    # Open directly to a specific page
task-manager --theme dark          # Try a theme temporarily without saving
task-manager --check               # Print a system snapshot to stdout and exit
task-manager --install             # (Re-)install desktop entry, shortcut, and taskbar pin
task-manager --uninstall           # Remove desktop entry, shortcut, and taskbar pin
```

## Requirements & Notes

- **Linux** with Python 3.9+, **PySide6**, and **psutil**.
- **GPU monitoring**: uses `nvidia-smi` for NVIDIA GPUs (supports multi-GPU setups).
- **Per-process network usage**: tracks TCP traffic of your own user's processes via `ss` (when installed).
- **Settings & data**: stored in `~/.config/TaskManager/TaskManager.conf` and `~/.local/share/TaskManager/app_history.json`.

## Development & Testing

See [DEVELOPING.md](DEVELOPING.md), [CONTRIBUTING.md](CONTRIBUTING.md), and [tm/themes/THEMES.md](tm/themes/THEMES.md).

```bash
python3 task_manager.py --check
QT_QPA_PLATFORM=offscreen python3 tests/smoke_test.py
```

## License

MIT License — see [LICENSE](LICENSE).
