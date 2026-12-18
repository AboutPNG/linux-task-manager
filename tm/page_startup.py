"""Startup apps page: what starts when you log in, like Windows 11's "Startup apps".

Sources:
  * XDG autostart entries (~/.config/autostart + /etc/xdg/autostart). A system entry is turned off
    per user by a copy in ~/.config/autostart with Hidden=true (what KDE's own settings do).
  * systemd user services enabled for the login (systemctl --user enable/disable, never start/stop).
  * Plasma login scripts: ~/.config/plasma-workspace/env/*.sh (turned off by renaming to
    *.sh.disabled, because Plasma sources every *.sh there) and ~/.config/autostart-scripts
    (turned off by removing the executable bit).

Non-GUI helpers (worker threads / tests): load_entries(), set_desktop_key(text, key, value),
write_atomic(path, text), set_xdg_enabled(entry, on), set_unit_enabled(entry, on),
set_script_enabled(entry, on), boot_info().
"""
import configparser
import datetime
import os
import re
import stat
import tempfile
import time

import psutil
from PySide6.QtCore import QItemSelectionModel, QSortFilterProxyModel, Qt, QTimer
from PySide6.QtGui import QColor, QFontDatabase, QGuiApplication, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QMenu, QMessageBox, QPlainTextEdit,
    QTreeView, QVBoxLayout, QWidget,
)

from . import common
from .common import (
    STATUS_COLORS, app_icon, command_button, icon, page_header, read_desktop_file, run_task, set_setting,
    setting, setup_tree,
)
from .page_services import PROTECTED_SERVICES, find_unit_file, parse_unit_file, systemctl_json, unit_value

HOME = os.path.expanduser("~")
CONFIG = os.environ.get("XDG_CONFIG_HOME") or os.path.join(HOME, ".config")
USER_AUTOSTART = os.path.join(CONFIG, "autostart")
SYSTEM_AUTOSTART = [os.path.join(d, "autostart") for d in
                    (os.environ.get("XDG_CONFIG_DIRS") or "/etc/xdg").split(":") if d]
ENV_DIR = os.path.join(CONFIG, "plasma-workspace", "env")
SCRIPTS_DIR = os.path.join(CONFIG, "autostart-scripts")
USER_UNIT_DIRS = (os.path.join(CONFIG, "systemd/user"),
                  os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.join(HOME, ".local/share"),
                               "systemd/user"))
LOGIN_TARGETS = {"default.target", "graphical-session.target", "graphical-session-pre.target",
                 "xdg-desktop-autostart.target", "plasma-workspace.target"}
DESKTOPS = [d.upper() for d in (os.environ.get("XDG_CURRENT_DESKTOP") or "KDE").split(":") if d]
DISABLED_UNITS_KEY = "startup/disabled_units"  # vendor units turned off here: keep listing them

# autostart entries that are part of the KDE desktop itself
DESKTOP_COMPONENTS = {
    "org.kde.plasmashell", "polkit-kde-authentication-agent-1", "pam_kwallet_init", "powerdevil",
    "at-spi-dbus-bus", "xembedsniproxy", "gmenudbusmenuproxy", "org.kde.plasma-fallback-session-restore",
    "kaccess", "baloo_file",
}

TYPE_APP, TYPE_UNIT, TYPE_SCRIPT = "Autostart app", "User service", "Login script"


# --------------------------------------------------------------------------- small helpers

def is_true(v):
    return str(v).strip().lower() in ("true", "1", "yes")


def localized(entry, key):
    lang = (os.environ.get("LC_MESSAGES") or os.environ.get("LANG") or "").split(".")[0].split("@")[0]
    keys = [f"{key}[{lang}]", f"{key}[{lang.split('_')[0]}]"] if lang and lang not in ("C", "POSIX") else []
    for k in keys + [key]:
        if entry.get(k):
            return entry[k]
    return ""


def systemd_escape(s):
    """Like `systemd-escape` (used for app-<id>@autostart.service names)."""
    out = []
    for i, ch in enumerate(s):
        if ch == "/":
            out.append("-")
        elif (ch.isascii() and ch.isalnum()) or ch in ":_" or (ch == "." and i > 0):
            out.append(ch)
        else:
            out.append("".join(f"\\x{b:02x}" for b in ch.encode()))
    return "".join(out)


def parse_duration(text):
    """'1min 15.584s' / '320ms' / '2h 3min' -> seconds (float) or None."""
    total, found = 0.0, False
    for num, unit in re.findall(r"([\d.]+)\s*(h|min|ms|us|µs|s)\b", text):
        try:
            n = float(num)
        except ValueError:
            continue
        total += n * {"h": 3600, "min": 60, "s": 1, "ms": 1e-3, "us": 1e-6, "µs": 1e-6}[unit]
        found = True
    return total if found else None


def fmt_seconds(s):
    if s is None:
        return "—"
    if s >= 60:
        m, sec = divmod(int(round(s)), 60)
        return f"{m} min {sec} s"
    return f"{s:.1f} s"


def kde_condition_ok(cond):
    """X-KDE-autostart-condition=rcfile:Group:Key:default -> bool (True when unknown)."""
    parts = (cond or "").split(":")
    if len(parts) != 4:
        return True
    rc, group, key, default = parts
    cp = configparser.RawConfigParser(interpolation=None, strict=False)
    cp.optionxform = str
    try:
        cp.read(os.path.join(CONFIG, rc), encoding="utf-8")
        if cp.has_option(group, key):
            return is_true(cp.get(group, key))
    except (configparser.Error, OSError, UnicodeError):
        pass
    return is_true(default)


def applies_here(e):
    only = [x.strip().upper() for x in (e.get("OnlyShowIn") or "").split(";") if x.strip()]
    nots = [x.strip().upper() for x in (e.get("NotShowIn") or "").split(";") if x.strip()]
    if only and not set(only) & set(DESKTOPS):
        return False
    if nots and set(nots) & set(DESKTOPS):
        return False
    try_exec = e.get("TryExec")
    if try_exec:
        import shutil
        if not (shutil.which(try_exec) or (os.path.isabs(try_exec) and os.access(try_exec, os.X_OK))):
            return False
    return True


def impact_for(seconds):
    if seconds is None:
        return "Not measured"
    if seconds < 0.3:
        return "Low"
    if seconds < 1.5:
        return "Medium"
    return "High"


IMPACT_ORDER = {"None": 0, "Not measured": 1, "Low": 2, "Medium": 3, "High": 4}


def clean_exec(cmd):
    """Exec= / ExecStart= for display: drop %f-style field codes and systemd prefixes."""
    cmd = re.sub(r"\s%[fFuUdDnNickvm]", "", cmd or "").strip()
    return cmd.lstrip("-@+!:").strip()


# --------------------------------------------------------------------------- data loading (worker)

def blame_times():
    """{unit: seconds} from `systemd-analyze --user blame` (empty if unavailable)."""
    r = common.run(["systemd-analyze", "--user", "blame", "--no-pager"], timeout=15)
    out = {}
    if r.returncode != 0:
        return out
    for line in r.stdout.splitlines():
        parts = line.strip().rsplit(" ", 1)
        if len(parts) == 2:
            secs = parse_duration(parts[0])
            if secs is not None:
                out[parts[1]] = secs
    return out


def boot_info():
    """{'boot': epoch, 'total': seconds or None, 'detail': analyze text}"""
    info = {"boot": psutil.boot_time(), "total": None, "detail": "", "firmware": None}
    r = common.run(["systemd-analyze", "time", "--no-pager"], timeout=15)
    first = (r.stdout or "").strip().splitlines()
    if r.returncode == 0 and first:
        info["detail"] = r.stdout.strip()
        m = re.search(r"=\s*(.+)$", first[0])
        if m:
            info["total"] = parse_duration(m.group(1))
        m = re.search(r"([\d.]+\w+(?:\s[\d.]+\w+)?)\s*\(firmware\)", first[0])
        if m:
            info["firmware"] = parse_duration(m.group(1))
    return info


def publisher_from_url(url):
    m = re.match(r"https?://([^/]+)/?([^/?#]*)", url or "")
    if not m:
        return ""
    host, first = m.group(1).lower(), m.group(2)
    if host.startswith("www."):
        host = host[4:]
    if host in ("github.com", "gitlab.com", "codeberg.org", "sourceforge.net", "sr.ht", "git.sr.ht") and first:
        return first.lstrip("~")
    known = {"kde.org": "KDE", "gnome.org": "GNOME", "freedesktop.org": "freedesktop.org",
             "cachyos.org": "CachyOS", "archlinux.org": "Arch Linux", "mozilla.org": "Mozilla",
             "google.com": "Google", "mullvad.net": "Mullvad", "safing.io": "Safing"}
    labels = host.split(".")
    for i in range(len(labels) - 1):
        dom = ".".join(labels[i:])
        if dom in known:
            return known[dom]
    name = labels[-2] if len(labels) >= 2 else host
    return name.upper() if len(name) <= 3 else name.capitalize()


def package_publishers(paths):
    """{path: publisher} using the system package manager (pacman, dpkg, or rpm)."""
    import shutil
    paths = [p for p in paths if p and not p.startswith(HOME)]
    if not paths:
        return {}
    if shutil.which("pacman"):
        r = common.run(["pacman", "-Qo"] + paths, timeout=20)
        owner = {}
        for line in r.stdout.splitlines():
            m = re.match(r"(.+) is owned by (\S+) ", line)
            if m:
                owner[m.group(1)] = m.group(2)
        if not owner:
            return {}
        r = common.run(["pacman", "-Qi"] + sorted(set(owner.values())), timeout=20)
        urls, name = {}, None
        for line in r.stdout.splitlines():
            if line.startswith("Name "):
                name = line.split(":", 1)[1].strip()
            elif line.startswith("URL ") and name:
                urls[name] = line.split(":", 1)[1].strip()
        return {p: publisher_from_url(urls.get(pkg, "")) or pkg for p, pkg in owner.items()}
    if shutil.which("dpkg-query"):
        r = common.run(["dpkg-query", "-S"] + paths, timeout=20)
        owner = {}
        for line in r.stdout.splitlines():
            if ": " in line:
                pkg, p = line.split(": ", 1)
                owner[p.strip()] = pkg.split(":", 1)[0].split(",", 1)[0].strip()
        if not owner:
            return {}
        r = common.run(["dpkg-query", "-W", "-f=${Package}\t${Homepage}\n"] + sorted(set(owner.values())),
                       timeout=20)
        urls = {}
        for line in r.stdout.splitlines():
            if "\t" in line:
                pkg, url = line.split("\t", 1)
                urls[pkg.strip()] = url.strip()
        return {p: publisher_from_url(urls.get(pkg, "")) or pkg for p, pkg in owner.items()}
    if shutil.which("rpm"):
        r = common.run(["rpm", "-qf", "--queryformat", "%{NAME}\t%{URL}\n"] + paths, timeout=20)
        lines = r.stdout.splitlines()
        if len(lines) == len(paths):
            out = {}
            for p, line in zip(paths, lines):
                if "\t" in line and "not owned" not in line:
                    pkg, url = line.split("\t", 1)
                    out[p] = publisher_from_url(url.strip()) or pkg.strip()
            return out
    return {}


def systemd_session():
    """True when Plasma was started with systemd (then X-systemd-skip entries are run by Plasma's own units)."""
    r = common.run(["systemctl", "--user", "is-active", "plasma-plasmashell.service",
                    "plasma-workspace.target"], timeout=5)
    return "active" in r.stdout.split()


def xdg_entries(blame, systemd_boot):
    files = {}  # desktop id -> {"system": path, "user": path}
    for d in reversed(SYSTEM_AUTOSTART):  # earlier dirs in XDG_CONFIG_DIRS win
        try:
            for fn in os.listdir(d):
                if fn.endswith(".desktop"):
                    files.setdefault(fn[:-8], {})["system"] = os.path.join(d, fn)
        except OSError:
            pass
    try:
        for fn in os.listdir(USER_AUTOSTART):
            if fn.endswith(".desktop"):
                files.setdefault(fn[:-8], {})["user"] = os.path.join(USER_AUTOSTART, fn)
    except OSError:
        pass
    out = []
    for did, where in files.items():
        path = where.get("user") or where.get("system")
        e = read_desktop_file(path)
        if not e:
            continue
        sys_e = read_desktop_file(where["system"]) if where.get("system") and where.get("user") else {}
        base = sys_e or e
        if not applies_here(base):
            continue
        if systemd_boot and is_true(base.get("X-systemd-skip")):
            continue  # a part of Plasma started by its own systemd service: not switchable here
        if e.get("Type", "Application") != "Application":
            continue
        hidden = is_true(e.get("Hidden", "false"))
        gnome_off = str(e.get("X-GNOME-Autostart-enabled", "true")).strip().lower() == "false"
        cond = e.get("X-KDE-autostart-condition") or base.get("X-KDE-autostart-condition")
        cond_ok = kde_condition_ok(cond) if cond else True
        enabled = not hidden and not gnome_off
        name = localized(e, "Name") or localized(base, "Name") or did
        publisher = ""
        if did.startswith("org.kde.") or any(k.startswith("X-KDE") for k in base):
            publisher = "KDE"
        secs = blame.get(f"app-{systemd_escape(did)}@autostart.service")
        out.append({
            "key": ("xdg", did), "kind": "xdg", "id": did, "name": name,
            "icon": e.get("Icon") or base.get("Icon") or "", "publisher": publisher,
            "enabled": enabled, "cond_ok": cond_ok, "cond": cond or "",
            "impact": "None" if not enabled else impact_for(secs) if secs is not None else "Not measured",
            "seconds": secs, "type": TYPE_APP, "command": clean_exec(e.get("Exec") or base.get("Exec")),
            "path": path, "user_path": where.get("user"), "system_path": where.get("system"),
            "comment": localized(e, "Comment") or localized(base, "Comment"),
            "component": did in DESKTOP_COMPONENTS,
        })
    return out


def unit_entries(blame):
    files = systemctl_json("user", "list-unit-files", "--type=service")
    remembered = set(setting(DISABLED_UNITS_KEY, []) or [])
    out = []
    for f in files:
        unit, state = f.get("unit_file", ""), f.get("state", "")
        if unit.endswith("@.service") or state not in ("enabled", "enabled-runtime", "disabled", "linked",
                                                         "linked-runtime"):
            continue
        path = find_unit_file("user", unit)
        if not path:
            continue
        real = os.path.realpath(path)
        mine = any(path.startswith(d + "/") or real.startswith(d + "/") for d in USER_UNIT_DIRS)
        parsed = parse_unit_file(path)
        wanted = set(" ".join(parsed.get("Install", {}).get("WantedBy", []) +
                              parsed.get("Install", {}).get("RequiredBy", [])).split())
        enabled = state.startswith(("enabled", "linked"))
        if not mine:
            if not wanted & LOGIN_TARGETS:
                continue
            if not enabled and unit not in remembered:
                continue
        secs = blame.get(unit)
        execs = parsed.get("Service", {}).get("ExecStart", [])
        out.append({
            "key": ("unit", unit), "kind": "unit", "id": unit, "unit": unit,
            "name": unit_value(parsed, "Unit", "Description") or unit, "icon": "",
            "publisher": "", "mine": mine, "enabled": enabled, "cond_ok": True, "cond": "",
            "impact": "None" if not enabled else impact_for(secs) if secs is not None else "Not measured",
            "seconds": secs, "type": TYPE_UNIT, "command": clean_exec(execs[0] if execs else ""),
            "path": path, "comment": unit, "state": state, "component": False,
        })
    return out


def script_entries():
    out = []
    for d, kind in ((ENV_DIR, "env"), (SCRIPTS_DIR, "script")):
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        for fn in names:
            path = os.path.join(d, fn)
            if not os.path.isfile(path) or fn.endswith("~"):
                continue
            if kind == "env":
                if fn.endswith(".sh"):
                    enabled = True
                elif fn.endswith(".sh.disabled"):
                    enabled = False
                else:
                    continue
                shown = fn[:-9] if fn.endswith(".disabled") else fn
            else:
                if fn.endswith(".desktop"):
                    continue
                enabled = os.access(path, os.X_OK)
                shown = fn[:-9] if fn.endswith(".disabled") else fn
            out.append({
                "key": ("script", path), "kind": "script", "script_kind": kind, "id": path, "name": shown,
                "icon": "text-x-script", "publisher": "", "enabled": enabled, "cond_ok": True, "cond": "",
                "impact": "None" if not enabled else "Not measured", "seconds": None, "type": TYPE_SCRIPT,
                "command": path, "path": path,
                "comment": "Sets up the environment when Plasma starts" if kind == "env" else "Runs at login",
                "component": False,
            })
    return out


def load_entries():
    """Worker: (entries, boot_info)."""
    blame = blame_times()
    entries = xdg_entries(blame, systemd_session()) + unit_entries(blame) + script_entries()
    pubs = package_publishers([e.get("system_path") or e["path"] for e in entries if e["kind"] != "script"])
    for e in entries:
        p = pubs.get(e.get("system_path") or e["path"])
        if p:
            e["publisher"] = p
    return entries, boot_info()


# --------------------------------------------------------------------------- changing entries (worker)

def write_atomic(path, text, mode=0o644):
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tm-", suffix=".tmp", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def set_desktop_key(text, key, value):
    """Set key=value in the [Desktop Entry] group, editing only that line (comments, translations
    and other groups stay exactly as they were). Adds the key right after the group header if absent."""
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    start, found, in_group = None, False, False
    for i, line in enumerate(lines):
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            in_group = s == "[Desktop Entry]"
            if in_group and start is None:
                start = i
            continue
        if in_group and "=" in s and not s.startswith("#") and s.split("=", 1)[0].strip() == key:
            lines[i] = f"{key}={value}\n"
            found = True
    if start is None:
        lines = [f"[Desktop Entry]\n{key}={value}\n"] + (["\n"] if lines else []) + lines
    elif not found:
        lines.insert(start + 1, f"{key}={value}\n")
    return "".join(lines)


def desktop_key_present(text, key):
    in_group = False
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            in_group = s == "[Desktop Entry]"
        elif in_group and "=" in s and s.split("=", 1)[0].strip() == key:
            return True
    return False


def set_xdg_enabled(entry, on):
    """Enable/disable an autostart entry for this user only. Returns a message."""
    user_path = entry.get("user_path") or os.path.join(USER_AUTOSTART, entry["id"] + ".desktop")
    src = user_path if os.path.exists(user_path) else entry.get("system_path")
    with open(src, encoding="utf-8", errors="surrogateescape") as f:
        text = f.read()
    text = set_desktop_key(text, "Hidden", "false" if on else "true")
    if on and desktop_key_present(text, "X-GNOME-Autostart-enabled"):
        text = set_desktop_key(text, "X-GNOME-Autostart-enabled", "true")
    mode = stat.S_IMODE(os.stat(user_path).st_mode) if os.path.exists(user_path) else 0o644
    write_atomic(user_path, text, mode)
    return user_path


def set_unit_enabled(entry, on):
    r = common.systemctl("user", "enable" if on else "disable", entry["unit"])
    if r.returncode != 0:
        lines = ((r.stderr or "") + (r.stdout or "")).strip().splitlines()
        raise RuntimeError(lines[-1] if lines else f"systemctl failed ({r.returncode})")
    return entry["unit"]


def set_script_enabled(entry, on):
    path = entry["path"]
    if entry.get("script_kind") == "env":
        if on and path.endswith(".disabled"):
            new = path[:-9]
        elif not on and not path.endswith(".disabled"):
            new = path + ".disabled"
        else:
            return path
        if os.path.exists(new):
            raise RuntimeError(f"{os.path.basename(new)} already exists")
        os.rename(path, new)
        return new
    st = os.stat(path)
    mode = stat.S_IMODE(st.st_mode)
    mode = (mode | ((mode & 0o444) >> 2) | stat.S_IXUSR) if on else (mode & ~0o111)
    os.chmod(path, mode)
    return path


def set_enabled(entry, on):
    kind = entry["kind"]
    if kind == "xdg":
        return set_xdg_enabled(entry, on)
    if kind == "unit":
        return set_unit_enabled(entry, on)
    return set_script_enabled(entry, on)


# --------------------------------------------------------------------------- properties dialog

class EntryProperties(QDialog):
    def __init__(self, entry, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"{entry['name']} Properties")
        self.setWindowIcon(self.entry_icon(entry))
        self.resize(720, 520)
        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        ic = QLabel()
        ic.setPixmap(self.entry_icon(entry).pixmap(40, 40))
        top.addWidget(ic, 0, Qt.AlignTop)
        form = QFormLayout()
        for label, value in (("Name:", entry["name"]), ("Type:", entry["type"]),
                             ("Publisher:", entry["publisher"] or "—"),
                             ("Status:", status_of(entry)[0]), ("Command:", entry["command"] or "—"),
                             ("File:", entry["path"])):
            form.addRow(label, self.field(value))
        if entry.get("system_path") and entry.get("user_path"):
            form.addRow("Original:", self.field(f"{entry['system_path']} (your copy above overrides it)"))
        top.addLayout(form, 1)
        lay.addLayout(top)
        text = QPlainTextEdit()
        text.setReadOnly(True)
        text.setLineWrapMode(QPlainTextEdit.NoWrap)
        text.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        try:
            with open(entry["path"], encoding="utf-8", errors="replace") as f:
                text.setPlainText(f.read())
        except OSError as e:
            text.setPlainText(str(e))
        lay.addWidget(text, 1)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    @staticmethod
    def field(text):
        """Read-only, selectable one-line field (long paths scroll instead of wrapping badly)."""
        v = QLineEdit(text)
        v.setReadOnly(True)
        v.setFrame(False)
        v.setStyleSheet("QLineEdit { background: transparent; }")
        v.setCursorPosition(0)
        v.setToolTip(text)
        return v

    @staticmethod
    def entry_icon(entry):
        if entry["kind"] == "unit":
            return icon("preferences-system-services", "system-run")
        if entry["kind"] == "script":
            return icon("text-x-script", "application-x-shellscript")
        return app_icon(entry.get("icon"))


def status_of(entry):
    """(text, tooltip)"""
    if not entry["enabled"]:
        return "Disabled", "Does not start when you log in"
    if not entry.get("cond_ok", True):
        rc = entry.get("cond", "").split(":")[0]
        return "Disabled", f"Turned off in the app's own settings ({rc})"
    return "Enabled", "Starts when you log in"


# --------------------------------------------------------------------------- page

COLS = ["Name", "Publisher", "Status", "Startup impact", "Type", "Command"]
C_NAME, C_PUB, C_STATUS, C_IMPACT, C_TYPE, C_CMD = range(6)
KEY_ROLE = Qt.UserRole + 1
SORT_ROLE = Qt.UserRole + 2


class StartupFilter(QSortFilterProxyModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.text = ""
        self.setSortRole(SORT_ROLE)
        self.setSortCaseSensitivity(Qt.CaseInsensitive)

    def set_text(self, t):
        self.text = (t or "").strip().lower()
        self.invalidateFilter()

    def filterAcceptsRow(self, row, parent):
        if not self.text:
            return True
        m = self.sourceModel()
        hay = " ".join(str(m.index(row, c, parent).data() or "") for c in range(len(COLS)))
        return self.text in hay.lower()


class Page(QWidget):
    title = "Startup apps"
    icon_name = "system-run"
    searchable = True

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.entries = {}
        self.loading = False
        self._reload_queued = False
        self.loaded = False

        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 4, 8, 4)
        self.b_enable = command_button("Enable", "dialog-ok-apply", "Start this app when you log in",
                                       lambda: self.set_selected(True))
        self.b_disable = command_button("Disable", "dialog-cancel", "Do not start this app when you log in",
                                        lambda: self.set_selected(False))
        self.b_loc = command_button("Open file location", "document-open-folder",
                                    "Show the startup entry in the file manager", self.open_location)
        self.b_props = command_button("Properties", "document-properties", "Details of the startup entry",
                                      self.properties)
        self.b_refresh = command_button("Refresh", "view-refresh", "Reload the list", self.reload)
        lay.addWidget(page_header(self.title, self.b_enable, self.b_disable, self.b_loc, self.b_props,
                                  self.b_refresh))

        info = QHBoxLayout()
        info.setContentsMargins(4, 0, 4, 4)
        self.count = QLabel("")
        self.count.setEnabled(False)
        info.addWidget(self.count)
        info.addStretch(1)
        self.boot = QLabel(f"Last boot: {self.fmt_time(psutil.boot_time())}")
        info.addWidget(self.boot)
        lay.addLayout(info)

        self.model = QStandardItemModel(0, len(COLS), self)
        self.model.setHorizontalHeaderLabels(COLS)
        self.proxy = StartupFilter(self)
        self.proxy.setSourceModel(self.model)
        self.view = QTreeView()
        self.view.setModel(self.proxy)
        setup_tree(self.view)
        self.view.sortByColumn(C_NAME, Qt.AscendingOrder)
        for c, w in zip(range(len(COLS)), (300, 150, 90, 110, 110, 420)):
            self.view.setColumnWidth(c, w)
        self.view.customContextMenuRequested.connect(self.context_menu)
        self.view.selectionModel().selectionChanged.connect(self.update_buttons)
        self.view.doubleClicked.connect(lambda _i: self.properties())
        lay.addWidget(self.view, 1)
        self.update_buttons()
        QTimer.singleShot(1500, self, self._preload)

    def _preload(self):
        if not self.loaded and not self.loading:
            self.reload()

    @staticmethod
    def fmt_time(epoch):
        dt = datetime.datetime.fromtimestamp(epoch)
        return dt.strftime("%a %d %b %Y, %H:%M")

    # ---- contract
    def on_shown(self):
        if not self.loaded and not self.loading:
            self.reload()

    def on_snapshot(self, snap):
        pass  # startup entries do not change by themselves; reloaded on show / Refresh / after changes

    def set_filter(self, text):
        self.proxy.set_text(text)
        self.update_count()

    # ---- loading
    def reload(self):
        if self.loading:
            self._reload_queued = True
            return
        self._reload_queued = False
        self.loading = True
        if not self.loaded:
            self.count.setText("Loading startup apps…")
        run_task(load_entries, done=self.on_loaded, failed=self.on_failed)

    def on_failed(self, msg):
        self.loading = False
        self.count.setText("Could not read the startup apps")
        self.ctx.status(f"Startup apps: {msg}")
        if self._reload_queued:
            self._reload_queued = False
            self.reload()

    def on_loaded(self, result):
        entries, boot = result
        self.loading = False
        self.loaded = True
        sel_keys = set(self.selected_keys())
        scroll = self.view.verticalScrollBar().value()
        self.entries = {e["key"]: e for e in entries}
        self.view.setSortingEnabled(False)
        self.model.removeRows(0, self.model.rowCount())
        for e in entries:
            self.model.appendRow(self.make_row(e))
        self.view.setSortingEnabled(True)
        sel = self.view.selectionModel()
        for r in range(self.proxy.rowCount()):
            idx = self.proxy.index(r, C_NAME)
            if idx.data(KEY_ROLE) in sel_keys:
                sel.select(idx, QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
                sel.setCurrentIndex(idx, QItemSelectionModel.SelectionFlag.NoUpdate)
        self.view.verticalScrollBar().setValue(scroll)

        text = f"Last boot: {self.fmt_time(boot['boot'])}"
        if boot.get("total") is not None:
            text += f"  ·  Startup took {fmt_seconds(boot['total'])}"
        self.boot.setText(text)
        tip = boot.get("detail") or "systemd-analyze is not available"
        if boot.get("firmware") is not None:
            tip = f"Firmware (BIOS/UEFI) time: {fmt_seconds(boot['firmware'])}\n\n" + tip
        self.boot.setToolTip(tip)
        self.update_count()
        self.update_buttons()
        if self._reload_queued:
            self._reload_queued = False
            self.reload()

    def make_row(self, e):
        items = [QStandardItem() for _ in COLS]
        items[C_NAME].setText(e["name"])
        items[C_NAME].setIcon(EntryProperties.entry_icon(e))
        items[C_NAME].setData(e["key"], KEY_ROLE)
        items[C_NAME].setData(e["name"].lower(), SORT_ROLE)
        tip = e["name"] + (f"\n{e['comment']}" if e.get("comment") and e["comment"] != e["name"] else "")
        items[C_NAME].setToolTip(tip)
        pub = e["publisher"] or "—"
        items[C_PUB].setText(pub)
        items[C_PUB].setData(pub.lower(), SORT_ROLE)
        st, st_tip = status_of(e)
        items[C_STATUS].setText(st)
        items[C_STATUS].setData(st, SORT_ROLE)
        items[C_STATUS].setToolTip(st_tip)
        if st == "Disabled":
            items[C_STATUS].setForeground(QColor(STATUS_COLORS["off"]))
        imp = e["impact"]
        items[C_IMPACT].setText(imp)
        items[C_IMPACT].setData(IMPACT_ORDER.get(imp, 0), SORT_ROLE)
        if e.get("seconds") is not None:
            items[C_IMPACT].setToolTip(f"Took {e['seconds'] * 1000:.0f} ms to start at the last login")
        if imp == "High":
            items[C_IMPACT].setForeground(QColor(STATUS_COLORS["bad"]))
        elif imp == "Medium":
            items[C_IMPACT].setForeground(QColor(STATUS_COLORS["busy"]))
        items[C_TYPE].setText(e["type"])
        items[C_TYPE].setData(e["type"], SORT_ROLE)
        items[C_CMD].setText(e["command"])
        items[C_CMD].setData(e["command"].lower(), SORT_ROLE)
        items[C_CMD].setToolTip(e["command"])
        return items

    def update_count(self):
        if not self.loaded:
            return
        n = len(self.entries)
        on = sum(1 for e in self.entries.values() if status_of(e)[0] == "Enabled")
        shown = self.proxy.rowCount()
        self.count.setText(f"{n} startup items · {on} enabled" + (f" · {shown} shown" if shown != n else ""))

    # ---- selection
    def selected_keys(self):
        out = []
        for idx in self.view.selectionModel().selectedRows(C_NAME):
            k = idx.data(KEY_ROLE)
            if k and k not in out:
                out.append(k)
        return out

    def selected(self):
        return [self.entries[k] for k in self.selected_keys() if k in self.entries]

    def update_buttons(self, *_):
        sel = self.selected()
        self.b_enable.setEnabled(any(not e["enabled"] for e in sel))
        self.b_disable.setEnabled(any(e["enabled"] for e in sel))
        self.b_loc.setEnabled(len(sel) == 1)
        self.b_props.setEnabled(len(sel) == 1)

    # ---- actions
    def confirm_change(self, entries, on):
        parent = self.ctx.window or self
        if on:
            blocked = [e for e in entries if not e.get("cond_ok", True)]
            if blocked:
                QMessageBox.information(parent, "Enable", f"“{blocked[0]['name']}” is also switched off in its "
                                        "own settings, so it may still not start until you turn it on there.")
            return True
        warn = []
        for e in entries:
            if e["kind"] == "unit" and e["unit"] in PROTECTED_SERVICES:
                warn.append(f"“{e['name']}” ({e['unit']}) is {PROTECTED_SERVICES[e['unit']]}.\n"
                            "It keeps running right now. Disabling only means it will NOT start by itself the "
                            "next time you log in or restart the computer; you would then have to start it "
                            "from the Services page.")
            elif e.get("component"):
                warn.append(f"“{e['name']}” is part of the KDE desktop. Without it, parts of the desktop "
                            "may not work after the next login.")
        if not warn:
            return True
        names = ", ".join(e["name"] for e in entries[:4]) + (" …" if len(entries) > 4 else "")
        return common.confirm(parent, "Disable startup app", f"Disable {names} at login?",
                              ok_text="Disable", informative="\n\n".join(warn), icon_kind=QMessageBox.Warning)

    @staticmethod
    def apply(entries, on):
        """Worker: [(entry name, ok, message)]."""
        out = []
        for e in entries:
            try:
                set_enabled(e, on)
                out.append((e["name"], True, ""))
            except Exception as ex:  # noqa: BLE001
                out.append((e["name"], False, str(ex)))
        return out

    def set_selected(self, on, entries=None):
        entries = [e for e in (entries if entries is not None else self.selected()) if e["enabled"] != on]
        if not entries or not self.confirm_change(entries, on):
            return None
        # remember vendor user units turned off here, so they stay listed
        rem = set(setting(DISABLED_UNITS_KEY, []) or [])
        for e in entries:
            if e["kind"] == "unit" and not e.get("mine"):
                (rem.discard if on else rem.add)(e["unit"])
        set_setting(DISABLED_UNITS_KEY, sorted(rem))

        def done(results):
            ok = [n for n, good, _m in results if good]
            bad = [(n, m) for n, good, m in results if not good]
            verb = "enabled" if on else "disabled"
            parts = []
            if ok:
                parts.append((f"“{ok[0]}”" if len(ok) == 1 else f"{len(ok)} items") + f" {verb} at login")
            if bad:
                parts.append(f"Could not change “{bad[0][0]}”: {bad[0][1]}")
            self.ctx.status("; ".join(parts), 8000)
            self.reload()
        return run_task(self.apply, entries, on, done=done,
                        failed=lambda m: (self.ctx.status(f"Startup apps: {m}", 8000), self.reload()))

    def open_location(self):
        sel = self.selected()
        if sel:
            from .actions import open_file_location
            if not open_file_location(sel[0]["path"]):
                self.ctx.status(f"Could not open {sel[0]['path']}")

    def properties(self):
        sel = self.selected()
        if sel:
            EntryProperties(sel[0], self.ctx.window or self).exec()

    def context_menu(self, pos):
        sel = self.selected()
        if not sel:
            return
        m = QMenu(self)
        a = m.addAction(icon("dialog-ok-apply"), "Enable", lambda: self.set_selected(True, sel))
        a.setEnabled(any(not e["enabled"] for e in sel))
        a = m.addAction(icon("dialog-cancel"), "Disable", lambda: self.set_selected(False, sel))
        a.setEnabled(any(e["enabled"] for e in sel))
        m.addSeparator()
        if len(sel) == 1:
            e = sel[0]
            m.addAction(icon("document-open-folder", "folder-open"), "Open file location", self.open_location)
            from .actions import search_online
            m.addAction(icon("internet-web-browser", "edit-find"), "Search online",
                        lambda: search_online(e["name"]))
            if e["kind"] == "unit":
                m.addAction(icon("preferences-system-services"), "Go to service",
                            lambda: self.ctx.goto("services", unit=e["unit"]))
        m.addAction(icon("edit-copy"), "Copy name",
                    lambda: QGuiApplication.clipboard().setText("\n".join(e["name"] for e in sel)))
        if len(sel) == 1:
            m.addSeparator()
            m.addAction(icon("document-properties"), "Properties", self.properties)
        m.exec(self.view.viewport().mapToGlobal(pos))
