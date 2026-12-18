#!/usr/bin/env bash
# Universal Linux installer for Task Manager for Linux (PySide6 + psutil).
# Supports Arch/CachyOS/Manjaro, Debian/Ubuntu/Mint/Pop!_OS, Fedora/RHEL/Nobara,
# openSUSE, Alpine, Void, Solus, Gentoo, NixOS, and any other distro with Python 3.9+.
set -euo pipefail

APP_DIR_NAME="linux-task-manager"
BIN_NAME="task-manager"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

SYSTEM_INSTALL=0
FORCE_VENV=0
NO_DEPS=0
NO_SHORTCUT=0
NO_PIN=0
ASSUME_YES=0
UNINSTALL=0
PURGE=0
CUSTOM_PREFIX=""

# Colors when attached to a terminal
if [[ -t 1 ]]; then
    C_BLUE=$'\033[1;34m'
    C_GREEN=$'\033[1;32m'
    C_YELLOW=$'\033[1;33m'
    C_RED=$'\033[1;31m'
    C_RESET=$'\033[0m'
else
    C_BLUE="" C_GREEN="" C_YELLOW="" C_RED="" C_RESET=""
fi

info()  { printf '%s[INFO]%s %s\n'  "$C_BLUE"   "$C_RESET" "$*"; }
ok()    { printf '%s[OK]%s   %s\n'  "$C_GREEN"  "$C_RESET" "$*"; }
warn()  { printf '%s[WARN]%s %s\n'  "$C_YELLOW" "$C_RESET" "$*" >&2; }
err()   { printf '%s[ERR]%s  %s\n'  "$C_RED"    "$C_RESET" "$*" >&2; }
die()   { err "$*"; exit 1; }

usage() {
    cat <<'EOF'
Usage: ./install.sh [OPTIONS]

Install Task Manager for Linux on any Linux distribution.

Options:
  --system         Install system-wide (/opt/linux-task-manager, /usr/local/bin)
  --prefix DIR     Install under a custom prefix (DIR/share/linux-task-manager, DIR/bin)
  --venv           Always create a dedicated Python virtual environment
  --no-deps        Skip automatic system package manager dependency installation
  --no-shortcut    Skip setting the Ctrl+Shift+Esc global keyboard shortcut
  --no-pin         Skip pinning to the taskbar (KDE Plasma)
  -y, --yes        Non-interactive mode (auto-confirm package manager prompts)
  --uninstall      Uninstall Task Manager (use with --system/--prefix if installed there)
  --purge          With --uninstall, also delete saved settings and app history
  -h, --help       Show this help message

Examples:
  ./install.sh                   # Recommended per-user install (~/.local)
  ./install.sh --venv            # Per-user install with isolated Python venv
  sudo ./install.sh --system     # System-wide install for all users
  ./install.sh --uninstall       # Remove per-user installation
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --system)      SYSTEM_INSTALL=1 ;;
        --prefix)      [[ $# -ge 2 ]] || die "--prefix requires a directory argument"; CUSTOM_PREFIX="$2"; shift ;;
        --prefix=*)    CUSTOM_PREFIX="${1#*=}" ;;
        --venv)        FORCE_VENV=1 ;;
        --no-deps)     NO_DEPS=1 ;;
        --no-shortcut) NO_SHORTCUT=1 ;;
        --no-pin)      NO_PIN=1 ;;
        -y|--yes)      ASSUME_YES=1 ;;
        --uninstall)   UNINSTALL=1 ;;
        --purge)       PURGE=1 ;;
        -h|--help)     usage; exit 0 ;;
        *)             die "Unknown option: $1 (try --help)" ;;
    esac
    shift
done

# Resolve target directories
if [[ -n "$CUSTOM_PREFIX" ]]; then
    INSTALL_DIR="${CUSTOM_PREFIX%/}/share/${APP_DIR_NAME}"
    BIN_DIR="${CUSTOM_PREFIX%/}/bin"
    if [[ "$SYSTEM_INSTALL" -eq 1 ]]; then
        DESKTOP_DIR="${CUSTOM_PREFIX%/}/share/applications"
    else
        DESKTOP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
    fi
elif [[ "$SYSTEM_INSTALL" -eq 1 ]]; then
    INSTALL_DIR="/opt/${APP_DIR_NAME}"
    BIN_DIR="/usr/local/bin"
    DESKTOP_DIR="/usr/share/applications"
else
    INSTALL_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/${APP_DIR_NAME}"
    BIN_DIR="${HOME}/.local/bin"
    DESKTOP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
fi

# Privilege helper (only invoked when root is actually needed)
SUDO_CMD=""
init_sudo() {
    if [[ "${EUID:-$(id -u)}" -eq 0 ]]; then
        SUDO_CMD=""
    elif command -v sudo >/dev/null 2>&1; then
        SUDO_CMD="sudo"
    elif command -v doas >/dev/null 2>&1; then
        SUDO_CMD="doas"
    else
        SUDO_CMD="__NONE__"
    fi
}

run_root() {
    init_sudo
    if [[ "$SUDO_CMD" == "__NONE__" ]]; then
        return 1
    elif [[ -z "$SUDO_CMD" ]]; then
        "$@"
    else
        "$SUDO_CMD" "$@"
    fi
}

# Detect OS and package manager
DISTRO_ID="unknown"
DISTRO_NAME="Linux"
PKG_MGR="none"

detect_distro() {
    if [[ -r /etc/os-release ]]; then
        # shellcheck disable=SC1091
        . /etc/os-release
        DISTRO_ID="${ID:-unknown}"
        DISTRO_NAME="${PRETTY_NAME:-${NAME:-Linux}}"
    fi
    for mgr in pacman apt-get dnf yum zypper apk xbps-install eopkg emerge; do
        if command -v "$mgr" >/dev/null 2>&1; then
            PKG_MGR="$mgr"
            break
        fi
    done
}

python_ok() {
    local py="$1"
    [[ -x "$py" ]] || command -v "$py" >/dev/null 2>&1 || return 1
    "$py" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1
}

deps_ok() {
    local py="$1"
    python_ok "$py" || return 1
    "$py" -c 'import PySide6.QtWidgets, PySide6.QtNetwork, psutil' >/dev/null 2>&1
}

install_distro_deps() {
    if [[ "$NO_DEPS" -eq 1 ]]; then
        info "Skipping system package installation (--no-deps)."
        return 0
    fi

    init_sudo
    if [[ "$SUDO_CMD" == "__NONE__" ]]; then
        warn "Neither root, sudo, nor doas is available; skipping system package manager step."
        return 0
    fi

    info "Detected: ${DISTRO_NAME} (package manager: ${PKG_MGR})"

    case "$PKG_MGR" in
        pacman)
            local flags=(--needed)
            [[ "$ASSUME_YES" -eq 1 ]] && flags+=(--noconfirm)
            info "Installing Python, PySide6, and psutil via pacman..."
            run_root pacman -S "${flags[@]}" python pyside6 python-psutil || \
                warn "pacman installation did not complete cleanly; will fall back to Python venv if needed."
            ;;
        apt-get)
            local flags=()
            [[ "$ASSUME_YES" -eq 1 ]] && flags+=(-y)
            info "Updating apt package index and installing base dependencies..."
            run_root apt-get update -qq || true
            # Base Python + Qt6 XCB/Wayland runtime libraries needed by both apt and pip PySide6
            run_root apt-get install "${flags[@]}" \
                python3 python3-venv python3-pip python3-psutil \
                libxcb-cursor0 libegl1 libgl1 libxkbcommon0 libdbus-1-3 || \
                warn "Some apt base packages could not be installed; continuing..."
            # Try distro PySide6 packages (available on Ubuntu 24.04+, Debian trixie/sid) unless --venv
            if [[ "$FORCE_VENV" -eq 0 ]]; then
                run_root apt-get install "${flags[@]}" \
                    python3-pyside6.qtwidgets python3-pyside6.qtnetwork python3-pyside6.qtgui python3-pyside6.qtcore \
                    >/dev/null 2>&1 || \
                    info "Distro PySide6 packages not available in apt repositories; will install via Python venv."
            fi
            ;;
        dnf|yum)
            local flags=()
            [[ "$ASSUME_YES" -eq 1 ]] && flags+=(-y)
            info "Installing Python, PySide6, and psutil via ${PKG_MGR}..."
            run_root "$PKG_MGR" install "${flags[@]}" python3 python3-pip python3-psutil \
                mesa-libEGL libxkbcommon xcb-util-cursor || true
            if [[ "$FORCE_VENV" -eq 0 ]]; then
                run_root "$PKG_MGR" install "${flags[@]}" python3-pyside6 >/dev/null 2>&1 || \
                    info "python3-pyside6 not available via ${PKG_MGR}; will install via Python venv."
            fi
            ;;
        zypper)
            local flags=()
            [[ "$ASSUME_YES" -eq 1 ]] && flags+=(--non-interactive)
            info "Installing Python, PySide6, and psutil via zypper..."
            run_root zypper "${flags[@]}" install --no-recommends python3 python3-pip python3-psutil \
                libxcb-cursor0 Mesa-libEGL1 || true
            if [[ "$FORCE_VENV" -eq 0 ]]; then
                run_root zypper "${flags[@]}" install --no-recommends python3-pyside6 >/dev/null 2>&1 || \
                    info "python3-pyside6 not available via zypper; will install via Python venv."
            fi
            ;;
        apk)
            info "Installing Python, PySide6, and psutil via apk..."
            run_root apk add --no-cache python3 py3-pip py3-psutil || true
            if [[ "$FORCE_VENV" -eq 0 ]]; then
                run_root apk add --no-cache py3-pyside6 >/dev/null 2>&1 || \
                    info "py3-pyside6 not available via apk; will install via Python venv."
            fi
            ;;
        xbps-install)
            local flags=(-S)
            [[ "$ASSUME_YES" -eq 1 ]] && flags+=(-y)
            info "Installing Python, PySide6, and psutil via xbps-install..."
            run_root xbps-install "${flags[@]}" python3 python3-pip python3-psutil || true
            if [[ "$FORCE_VENV" -eq 0 ]]; then
                run_root xbps-install "${flags[@]}" python3-PySide6 >/dev/null 2>&1 || \
                    info "python3-PySide6 not available via xbps; will install via Python venv."
            fi
            ;;
        eopkg)
            local flags=()
            [[ "$ASSUME_YES" -eq 1 ]] && flags+=(-y)
            info "Installing Python, PySide6, and psutil via eopkg..."
            run_root eopkg install "${flags[@]}" python3 python3-psutil || true
            if [[ "$FORCE_VENV" -eq 0 ]]; then
                run_root eopkg install "${flags[@]}" pyside6 >/dev/null 2>&1 || \
                    info "pyside6 not available via eopkg; will install via Python venv."
            fi
            ;;
        emerge)
            warn "Gentoo detected: please ensure dev-lang/python, dev-python/pyside, and dev-python/psutil are installed (or use --venv)."
            ;;
        *)
            warn "Unsupported or undetected package manager (${PKG_MGR}); ensure Python 3.9+ and Qt6 runtime libraries are installed."
            ;;
    esac
}

do_uninstall() {
    info "Uninstalling Task Manager from ${INSTALL_DIR}..."

    if [[ "$SYSTEM_INSTALL" -eq 1 && "${EUID:-$(id -u)}" -ne 0 ]]; then
        die "System uninstall requires root privileges. Re-run with: sudo ./install.sh --system --uninstall"
    fi

    # Remove desktop launcher / shortcut / taskbar pin for user installs
    if [[ "$SYSTEM_INSTALL" -eq 0 && -f "${INSTALL_DIR}/task_manager.py" ]]; then
        local py="${INSTALL_DIR}/venv/bin/python3"
        [[ -x "$py" ]] || py="$(command -v python3 || true)"
        if [[ -n "$py" ]]; then
            "$py" "${INSTALL_DIR}/task_manager.py" --uninstall || true
        fi
    fi

    if [[ -f "${DESKTOP_DIR}/task-manager.desktop" ]]; then
        rm -f "${DESKTOP_DIR}/task-manager.desktop"
        ok "Removed ${DESKTOP_DIR}/task-manager.desktop"
        if command -v update-desktop-database >/dev/null 2>&1; then
            update-desktop-database "$DESKTOP_DIR" >/dev/null 2>&1 || true
        fi
    fi

    if [[ -e "${BIN_DIR}/${BIN_NAME}" ]]; then
        rm -f "${BIN_DIR}/${BIN_NAME}"
        ok "Removed ${BIN_DIR}/${BIN_NAME}"
    fi

    if [[ -d "${INSTALL_DIR}" ]]; then
        rm -rf "${INSTALL_DIR}"
        ok "Removed ${INSTALL_DIR}"
    fi

    if [[ "$PURGE" -eq 1 ]]; then
        rm -rf "${XDG_CONFIG_HOME:-$HOME/.config}/TaskManager" \
               "${XDG_DATA_HOME:-$HOME/.local/share}/TaskManager"
        ok "Purged user settings and app history."
    else
        info "User settings (~/.config/TaskManager) and history (~/.local/share/TaskManager) were kept. Pass --purge to delete them."
    fi

    ok "Uninstall complete."
}

do_install() {
    [[ -f "${SCRIPT_DIR}/task_manager.py" && -d "${SCRIPT_DIR}/tm" ]] || \
        die "Run install.sh from the repository root (task_manager.py not found in ${SCRIPT_DIR})."

    if [[ "$SYSTEM_INSTALL" -eq 1 && "${EUID:-$(id -u)}" -ne 0 ]]; then
        die "System-wide installation requires root privileges. Re-run with: sudo ./install.sh --system"
    fi

    detect_distro

    # 1. Ensure Python & dependencies are available
    local sys_py
    sys_py="$(command -v python3 || true)"

    if [[ "$FORCE_VENV" -eq 1 ]] || [[ -z "$sys_py" ]] || ! deps_ok "$sys_py"; then
        install_distro_deps
        sys_py="$(command -v python3 || true)"
    else
        info "Python 3, PySide6, and psutil are already installed."
    fi

    if [[ -z "$sys_py" ]] || ! python_ok "$sys_py"; then
        die "Python 3.9 or newer is required, but was not found. Please install python3 and re-run."
    fi

    # 2. Copy application files to INSTALL_DIR (preserving an existing venv if rebuilding)
    info "Installing application files into ${INSTALL_DIR}..."
    mkdir -p "$INSTALL_DIR" "$BIN_DIR" "$DESKTOP_DIR"

    rm -rf "${INSTALL_DIR}/tm"
    cp -a "${SCRIPT_DIR}/task_manager.py" "${INSTALL_DIR}/task_manager.py"
    cp -a "${SCRIPT_DIR}/tm" "${INSTALL_DIR}/tm"
    [[ -f "${SCRIPT_DIR}/requirements.txt" ]] && cp -a "${SCRIPT_DIR}/requirements.txt" "${INSTALL_DIR}/requirements.txt"
    [[ -f "${SCRIPT_DIR}/LICENSE" ]]          && cp -a "${SCRIPT_DIR}/LICENSE"          "${INSTALL_DIR}/LICENSE"
    [[ -f "${SCRIPT_DIR}/README.md" ]]        && cp -a "${SCRIPT_DIR}/README.md"        "${INSTALL_DIR}/README.md"

    # Strip any stray bytecode caches
    find "${INSTALL_DIR}" -name "__pycache__" -type d -exec rm -rf {} + 2>/dev/null || true
    find "${INSTALL_DIR}" -name "*.pyc" -delete 2>/dev/null || true
    chmod 755 "${INSTALL_DIR}/task_manager.py"

    # 3. Choose runtime Python: native system Python if deps work (unless --venv), otherwise isolated venv
    local runtime_py="$sys_py"
    if [[ "$FORCE_VENV" -eq 1 ]] || ! deps_ok "$sys_py"; then
        local venv_dir="${INSTALL_DIR}/venv"
        info "Setting up isolated Python virtual environment in ${venv_dir}..."
        "$sys_py" -m venv "$venv_dir" || \
            die "Failed to create Python virtual environment. Install python3-venv (or equivalent) and re-run."
        runtime_py="${venv_dir}/bin/python3"
        info "Installing PySide6 and psutil into the virtual environment..."
        "${venv_dir}/bin/pip" install --upgrade pip >/dev/null 2>&1 || true
        "${venv_dir}/bin/pip" install -r "${INSTALL_DIR}/requirements.txt" || \
            die "pip install failed. Check your internet connection or install PySide6 and psutil via your package manager."
    fi

    deps_ok "$runtime_py" || die "PySide6 or psutil still cannot be imported by ${runtime_py}."
    ok "Using Python runtime: ${runtime_py}"

    # 4. Install executable wrapper command
    local wrapper="${BIN_DIR}/${BIN_NAME}"
    cat > "$wrapper" <<EOF
#!/usr/bin/env sh
exec "${runtime_py}" "${INSTALL_DIR}/task_manager.py" "\$@"
EOF
    chmod 755 "$wrapper"
    ok "Installed launcher command: ${wrapper}"

    # 5. Install desktop entry, optional global shortcut, and optional taskbar pin
    if [[ "$SYSTEM_INSTALL" -eq 1 ]]; then
        local desktop_path="${DESKTOP_DIR}/task-manager.desktop"
        "$runtime_py" -c "
import sys
sys.path.insert(0, sys.argv[1])
from tm import launcher
with open(sys.argv[2], 'w') as f:
    f.write(launcher.desktop_entry(with_shortcut=True, exec_cmd=sys.argv[3]))
" "${INSTALL_DIR}" "${desktop_path}" "${wrapper}"
        chmod 644 "$desktop_path"
        if command -v update-desktop-database >/dev/null 2>&1; then
            update-desktop-database "$DESKTOP_DIR" >/dev/null 2>&1 || true
        fi
        ok "Installed system desktop entry: ${desktop_path}"
        info "Each user can optionally run '${BIN_NAME} --install' to register the Ctrl+Shift+Esc shortcut."
    else
        local install_args=(--install)
        [[ "$NO_SHORTCUT" -eq 1 ]] && install_args+=(--no-shortcut)
        [[ "$NO_PIN" -eq 1 ]]      && install_args+=(--no-pin)
        TM_EXEC_CMD="$wrapper" "$runtime_py" "${INSTALL_DIR}/task_manager.py" "${install_args[@]}" || \
            warn "Desktop shortcut/pin step reported a warning; the app itself is installed and ready."
    fi

    # 6. Verify installation
    info "Verifying installation..."
    if "$wrapper" --check >/dev/null 2>&1; then
        ok "Verification passed (${BIN_NAME} --check)."
    else
        warn "Verification check exited with a warning; try running '${wrapper} --check' to inspect."
    fi

    # 7. PATH check
    case ":${PATH}:" in
        *":${BIN_DIR}:"*) ;;
        *)
            warn "${BIN_DIR} is not currently in your PATH."
            info "Add this line to your ~/.bashrc or ~/.zshrc:"
            printf '    export PATH="%s:$PATH"\n' "$BIN_DIR"
            ;;
    esac

    printf '\n'
    ok "Task Manager for Linux installed successfully!"
    info "Run '${BIN_NAME}' from a terminal, open 'Task Manager' from your app menu, or press Ctrl+Shift+Esc."
}

if [[ "$UNINSTALL" -eq 1 ]]; then
    do_uninstall
else
    do_install
fi
