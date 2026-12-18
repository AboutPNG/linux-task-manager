"""Install the app launcher (.desktop file) and optional Ctrl+Shift+Esc global shortcut.

The .desktop file goes to $XDG_DATA_HOME/applications/task-manager.desktop (defaults to
~/.local/share/applications/task-manager.desktop), which works across all Freedesktop-compliant
Linux desktops (KDE Plasma, GNOME, XFCE, Cinnamon, MATE, LXQt, etc.).

Global shortcut registration supports:
  - KDE Plasma (via kglobalaccel D-Bus API + X-KDE-Shortcuts)
  - GNOME / Ubuntu / Pop!_OS (via gsettings custom-keybindings)
  - XFCE (via xfconf-query)
Other desktop environments / window managers (Hyprland, Sway, i3, etc.) still get the desktop
launcher and can bind Ctrl+Shift+Esc to `task-manager` in their own shortcut settings.
"""
import ast
import os
import re
import shlex
import shutil
import sys

from . import APP_ID, APP_NAME
from .common import run

SHORTCUT_TEXT = "Ctrl+Shift+Esc"
# Qt key codes: Ctrl 0x04000000 | Shift 0x02000000 | Esc 0x01000000
SHORTCUT_CODE = 0x04000000 | 0x02000000 | 0x01000000

COMPONENT = APP_ID + ".desktop"
ACTION_ID = [COMPONENT, "_launch", APP_NAME, APP_NAME]
MAIN_SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "task_manager.py")

JUMP_LIST = [  # (page key, menu text, icon)
    ("processes", "Processes", "view-list-tree"),
    ("performance", "Performance", "utilities-system-monitor"),
    ("history", "App history", "view-history"),
    ("startup", "Startup apps", "system-run"),
    ("users", "Users", "system-users"),
    ("details", "Details", "view-list-details"),
    ("services", "Services", "preferences-system-services"),
]

_MODS = [(0x10000000, "Meta"), (0x04000000, "Ctrl"), (0x08000000, "Alt"), (0x02000000, "Shift")]
_KEYS = {0x01000000: "Esc", 0x01000001: "Tab", 0x01000004: "Return", 0x01000007: "Del",
         0x01000010: "Home", 0x01000011: "End"}

GNOME_BINDING_PATH = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/task-manager/"
GNOME_MEDIA_SCHEMA = "org.gnome.settings-daemon.plugins.media-keys"
GNOME_CUSTOM_SCHEMA = f"{GNOME_MEDIA_SCHEMA}.custom-keybinding:{GNOME_BINDING_PATH}"
XFCE_BINDING_PROP = "/commands/custom/<Primary><Shift>Escape"


def desktop_dir():
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(base, "applications")


def desktop_file():
    return os.path.join(desktop_dir(), APP_ID + ".desktop")


def _desktop_env():
    de = (os.environ.get("XDG_CURRENT_DESKTOP") or os.environ.get("DESKTOP_SESSION") or "").lower()
    if "kde" in de or "plasma" in de:
        return "kde"
    if "gnome" in de or "ubuntu" in de or "unity" in de or "pop" in de:
        return "gnome"
    if "xfce" in de:
        return "xfce"
    return de or "unknown"


def _exec_command(exec_cmd=None):
    """Command string used in Exec= and shortcut bindings."""
    if exec_cmd:
        return exec_cmd
    env_cmd = os.environ.get("TM_EXEC_CMD", "").strip()
    if env_cmd:
        return env_cmd
    python = sys.executable or "/usr/bin/python3"
    return f"{shlex.quote(python)} {shlex.quote(MAIN_SCRIPT)}"


def key_text(code):
    """Qt combined key code -> 'Ctrl+Shift+Esc'."""
    parts = [name for bit, name in _MODS if code & bit]
    key = code & 0x01FFFFFF
    if key in _KEYS:
        parts.append(_KEYS[key])
    elif 0x01000030 <= key <= 0x01000052:
        parts.append(f"F{key - 0x01000030 + 1}")
    elif 0x20 <= key < 0x7f:
        parts.append(chr(key))
    elif key:
        parts.append(hex(key))
    return "+".join(parts)


def desktop_entry(with_shortcut=True, exec_cmd=None):
    cmd = _exec_command(exec_cmd)
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        f"Name={APP_NAME}",
        "GenericName=Task Manager",
        "Comment=See and end running programs, check performance, manage startup apps and services",
        f"Exec={cmd}",
        "Icon=utilities-system-monitor",
        "Terminal=false",
        "Categories=System;Monitor;Qt;",
        "Keywords=task;manager;process;kill;end task;performance;cpu;memory;gpu;services;startup;",
        "StartupNotify=true",
        f"StartupWMClass={APP_ID}",
    ]
    if with_shortcut:
        lines.append(f"X-KDE-Shortcuts={SHORTCUT_TEXT}")
    # Right-click menu of the app's taskbar / app-menu icon ("jump list"): open a page directly.
    lines.append("Actions=" + ";".join(k for k, _n, _i in JUMP_LIST) + ";")
    for key, name, ic in JUMP_LIST:
        lines += ["", f"[Desktop Action {key}]", f"Name={name}", f"Icon={ic}",
                  f"Exec={cmd} --page {key}"]
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- KDE Plasma shortcuts

def _gdbus(method, *args):
    return run(["gdbus", "call", "--session", "--dest", "org.kde.kglobalaccel", "--object-path",
                "/kglobalaccel", "--method", f"org.kde.KGlobalAccel.{method}", *args], timeout=10)


def _aslist(items):
    return "[" + ", ".join("'" + s.replace("'", "\\'") + "'" for s in items) + "]"


def _kde_current_shortcut():
    if not shutil.which("gdbus"):
        return ""
    r = _gdbus("shortcutKeys", _aslist(ACTION_ID))
    if r.returncode != 0:
        return ""
    codes = [int(x) for x in re.findall(r"\(\[(\d+)", r.stdout)]
    return ", ".join(key_text(c) for c in codes if c)


def _kde_shortcut_conflict():
    r = _gdbus("getGlobalShortcutsByKey", str(SHORTCUT_CODE))
    if r.returncode != 0 or "[]" in r.stdout:
        return ""
    names = re.findall(r"\('([^']*)', '([^']*)', '([^']*)', '([^']*)'", r.stdout)
    for n in names:
        if n[0] != "_launch" or COMPONENT not in n:
            return f"{n[3] or n[2]} – {n[1] or n[0]}"
    return ""


# --------------------------------------------------------------------------- GNOME shortcuts

def _gnome_list():
    r = run(["gsettings", "get", GNOME_MEDIA_SCHEMA, "custom-keybindings"], timeout=10)
    if r.returncode != 0:
        return None
    raw = r.stdout.strip()
    if raw.startswith("@as "):
        raw = raw[4:].strip()
    try:
        val = ast.literal_eval(raw)
        return list(val) if isinstance(val, (list, tuple)) else []
    except (SyntaxError, ValueError):
        return []


def _gnome_current_shortcut():
    if not shutil.which("gsettings"):
        return ""
    lst = _gnome_list()
    if not lst or GNOME_BINDING_PATH not in lst:
        return ""
    r = run(["gsettings", "get", GNOME_CUSTOM_SCHEMA, "binding"], timeout=10)
    if r.returncode != 0:
        return ""
    b = r.stdout.strip().strip("'\"")
    if not b or b == "disabled":
        return ""
    return b.replace("<Primary>", "Ctrl+").replace("<Control>", "Ctrl+").replace("<Shift>", "Shift+")


def _gnome_install_shortcut(cmd):
    if not shutil.which("gsettings"):
        return False, "gsettings is not installed; set Ctrl+Shift+Esc in GNOME Settings → Keyboard."
    lst = _gnome_list()
    if lst is None:
        return False, "GNOME keyboard schema is unavailable; set Ctrl+Shift+Esc in Settings → Keyboard."
    if GNOME_BINDING_PATH not in lst:
        lst.append(GNOME_BINDING_PATH)
        r = run(["gsettings", "set", GNOME_MEDIA_SCHEMA, "custom-keybindings", repr(lst)], timeout=10)
        if r.returncode != 0:
            return False, f"Could not update GNOME custom keybindings ({r.stderr.strip()[:160]})."
    for k, v in (("name", APP_NAME), ("command", cmd), ("binding", "<Primary><Shift>Escape")):
        r = run(["gsettings", "set", GNOME_CUSTOM_SCHEMA, k, v], timeout=10)
        if r.returncode != 0:
            return False, f"Could not set GNOME shortcut ({r.stderr.strip()[:160]})."
    return True, f"Press {SHORTCUT_TEXT} anywhere to open {APP_NAME}."


def _gnome_uninstall_shortcut():
    if not shutil.which("gsettings"):
        return
    lst = _gnome_list()
    if lst and GNOME_BINDING_PATH in lst:
        lst = [p for p in lst if p != GNOME_BINDING_PATH]
        run(["gsettings", "set", GNOME_MEDIA_SCHEMA, "custom-keybindings", repr(lst)], timeout=10)


# --------------------------------------------------------------------------- XFCE shortcuts

def _xfce_current_shortcut():
    if not shutil.which("xfconf-query"):
        return ""
    r = run(["xfconf-query", "-c", "xfce4-keyboard-shortcuts", "-p", XFCE_BINDING_PROP], timeout=10)
    if r.returncode == 0 and ("task_manager" in r.stdout or "task-manager" in r.stdout):
        return SHORTCUT_TEXT
    return ""


def _xfce_install_shortcut(cmd):
    if not shutil.which("xfconf-query"):
        return False, "xfconf-query is not installed; set Ctrl+Shift+Esc in XFCE Keyboard Settings."
    r = run(["xfconf-query", "-c", "xfce4-keyboard-shortcuts", "-p", XFCE_BINDING_PROP,
             "-n", "-t", "string", "-s", cmd], timeout=10)
    if r.returncode == 0:
        return True, f"Press {SHORTCUT_TEXT} anywhere to open {APP_NAME}."
    return False, f"Could not set XFCE shortcut ({r.stderr.strip()[:160]})."


def _xfce_uninstall_shortcut():
    if shutil.which("xfconf-query") and _xfce_current_shortcut():
        run(["xfconf-query", "-c", "xfce4-keyboard-shortcuts", "-p", XFCE_BINDING_PROP, "-r"], timeout=10)


# --------------------------------------------------------------------------- unified shortcut API

def current_shortcut():
    """The global shortcut currently assigned to Task Manager, as text ('' if none)."""
    de = _desktop_env()
    if de == "kde":
        return _kde_current_shortcut()
    if de == "gnome":
        return _gnome_current_shortcut()
    if de == "xfce":
        return _xfce_current_shortcut()
    return _kde_current_shortcut() or _gnome_current_shortcut() or _xfce_current_shortcut()


def shortcut_conflict():
    """Name of another action already using Ctrl+Shift+Esc (KDE), or ''."""
    return _kde_shortcut_conflict() if _desktop_env() == "kde" else ""


def install(set_shortcut=True, exec_cmd=None):
    """Write the .desktop launcher and (optionally) register Ctrl+Shift+Esc. -> (ok, message)."""
    d_dir = desktop_dir()
    d_file = desktop_file()
    os.makedirs(d_dir, exist_ok=True)
    tmp = d_file + ".tmp"
    with open(tmp, "w") as f:
        f.write(desktop_entry(with_shortcut=set_shortcut, exec_cmd=exec_cmd))
    os.chmod(tmp, 0o755)
    os.replace(tmp, d_file)
    msgs = [f"Launcher installed: {d_file} (find '{APP_NAME}' in the app menu)."]
    if shutil.which("update-desktop-database"):
        run(["update-desktop-database", d_dir], timeout=30)
    if shutil.which("kbuildsycoca6"):
        run(["kbuildsycoca6"], timeout=60)  # let Plasma (and kglobalaccel) see the new launcher
    if not set_shortcut:
        return True, " ".join(msgs)

    de = _desktop_env()
    cmd = _exec_command(exec_cmd)
    if de == "kde":
        if not shutil.which("gdbus"):
            return True, " ".join(msgs + ["gdbus is missing, so the shortcut becomes active after the "
                                          "next login."])
        conflict = _kde_shortcut_conflict()
        if conflict:
            return False, " ".join(msgs + [f"{SHORTCUT_TEXT} is already used by {conflict}. Change it in "
                                           "System Settings → Keyboard → Shortcuts."])
        r1 = _gdbus("doRegister", _aslist(ACTION_ID))
        r2 = _gdbus("setForeignShortcutKeys", _aslist(ACTION_ID), f"[([{SHORTCUT_CODE}, 0, 0, 0],)]")
        cur = _kde_current_shortcut()
        if r1.returncode == 0 and r2.returncode == 0 and SHORTCUT_TEXT in cur:
            msgs.append(f"Press {SHORTCUT_TEXT} anywhere to open {APP_NAME}.")
            return True, " ".join(msgs)
        err = (r2.stderr or r1.stderr).strip()[:200]
        return False, " ".join(msgs + [f"Could not set the shortcut right now ({err or 'unknown error'}); "
                                       "it should work after the next login."])
    if de == "gnome":
        ok, msg = _gnome_install_shortcut(cmd)
        msgs.append(msg)
        return ok, " ".join(msgs)
    if de == "xfce":
        ok, msg = _xfce_install_shortcut(cmd)
        msgs.append(msg)
        return ok, " ".join(msgs)

    msgs.append(f"To open {APP_NAME} with {SHORTCUT_TEXT}, bind it to '{cmd}' in your desktop or "
                "window manager's keyboard shortcut settings.")
    return True, " ".join(msgs)


def uninstall():
    """Remove the launcher, the shortcut and the taskbar pin."""
    unpin_from_taskbar()
    if shutil.which("gdbus"):
        _gdbus("setForeignShortcutKeys", _aslist(ACTION_ID), "@a(ai) []")
        _gdbus("unRegister", _aslist(ACTION_ID))
    _gnome_uninstall_shortcut()
    _xfce_uninstall_shortcut()
    try:
        os.remove(desktop_file())
    except FileNotFoundError:
        pass
    if shutil.which("update-desktop-database"):
        run(["update-desktop-database", desktop_dir()], timeout=30)
    if shutil.which("kbuildsycoca6"):
        run(["kbuildsycoca6"], timeout=60)
    return True, "Launcher, shortcut and taskbar pin removed."


# --------------------------------------------------------------------------- taskbar pin (KDE Plasma)

LAUNCHER_URL = f"applications:{APP_ID}.desktop"
_TASKBAR_TYPES = '["org.kde.plasma.icontasks", "org.kde.plasma.taskmanager"]'


def _plasma_script(js):
    """Run a Plasma desktop script (the supported way to change panels live). -> (ok, output)."""
    tool = shutil.which("qdbus6") or shutil.which("qdbus")
    if not tool:
        return False, "qdbus6 is not installed"
    r = run([tool, "org.kde.plasmashell", "/PlasmaShell", "org.kde.PlasmaShell.evaluateScript", js],
            timeout=20)
    return r.returncode == 0, (r.stdout + r.stderr).strip()


def _taskbar_js(mode):
    """mode: 'pin' | 'unpin' | 'query'. Prints 'yes'/'no' (query) or how many taskbars changed."""
    return """
var types = %s, url = "%s", mode = "%s", changed = 0, found = 0;
panels().forEach(function (p) {
  p.widgets().forEach(function (w) {
    if (types.indexOf(w.type) < 0) return;
    w.currentConfigGroup = ["General"];
    var cur = w.readConfig("launchers", "");
    var list = (typeof cur === "string") ? (cur ? cur.split(",") : []) : cur.slice();
    var has = list.indexOf(url) >= 0;
    if (has) found++;
    if (mode == "pin" && !has) { list.push(url); w.writeConfig("launchers", list); w.reloadConfig(); changed++; }
    if (mode == "unpin" && has) { list.splice(list.indexOf(url), 1); w.writeConfig("launchers", list); w.reloadConfig(); changed++; }
  });
});
print(mode == "query" ? (found ? "yes" : "no") : String(changed));
""" % (_TASKBAR_TYPES, LAUNCHER_URL, mode)


def is_pinned():
    if _desktop_env() != "kde":
        return False
    ok, out = _plasma_script(_taskbar_js("query"))
    return ok and out.strip().endswith("yes")


def pin_to_taskbar():
    """Add Task Manager to the Plasma taskbar's pinned apps (needs the .desktop launcher)."""
    if not os.path.exists(desktop_file()):
        install(set_shortcut=False)
    if _desktop_env() != "kde":
        return True, ("Automatic taskbar pinning is supported on KDE Plasma; on other desktops, "
                      f"pin '{APP_NAME}' from your application launcher.")
    if is_pinned():
        return True, "Task Manager is already pinned to the taskbar."
    ok, out = _plasma_script(_taskbar_js("pin"))
    if ok and is_pinned():
        return True, ("Task Manager is now pinned to the taskbar. Right-click its icon to jump "
                      "straight to Processes, Performance, Services and more.")
    return False, f"Could not pin Task Manager to the taskbar ({out[:200] or 'Plasma did not answer'})."


def unpin_from_taskbar():
    if _desktop_env() != "kde":
        return True, ""
    ok, out = _plasma_script(_taskbar_js("unpin"))
    return ok, "Task Manager was removed from the taskbar." if ok else out[:200]
