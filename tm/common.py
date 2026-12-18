"""Shared helpers: background tasks, formatting, Windows-like colors, page header, settings."""
from concurrent.futures import ThreadPoolExecutor
import configparser
import itertools
import os
import subprocess

from PySide6.QtCore import QCoreApplication, QObject, QSettings, Qt, Signal
from PySide6.QtGui import QColor, QFont, QIcon
from PySide6.QtWidgets import (
    QAbstractItemView, QHBoxLayout, QHeaderView, QLabel, QMessageBox, QSizePolicy, QTreeView,
    QWidget,
)

from . import APP_NAME

# --------------------------------------------------------------------------- settings

UPDATE_SPEEDS = {  # Windows: High = 0.5 s, Normal = 1 s, Low = 4 s, Paused
    "high": 500, "normal": 1000, "low": 4000, "paused": 0,
}


_SETTINGS = None
_SETTINGS_HOME = None


def settings():
    """QSettings for the app (~/.config/TaskManager/TaskManager.conf)."""
    global _SETTINGS, _SETTINGS_HOME
    cfg_home = os.environ.get("XDG_CONFIG_HOME")
    if _SETTINGS is None or _SETTINGS_HOME != cfg_home:
        _SETTINGS = QSettings("TaskManager", "TaskManager")
        _SETTINGS_HOME = cfg_home
    return _SETTINGS


def setting(key, default=None, type_=None):
    s = settings()
    if type_ is bool:
        v = s.value(key, default)
        return v if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes")
    if type_ is not None:
        return s.value(key, default, type=type_)
    return s.value(key, default)


def set_setting(key, value):
    settings().setValue(key, value)


# --------------------------------------------------------------------------- subprocess

def run(cmd, timeout=10, input=None):
    """Run a command, never raise: returns CompletedProcess (returncode 1 + stderr on failure)."""
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, input=input)
    except (OSError, subprocess.SubprocessError) as e:
        return subprocess.CompletedProcess(cmd, 1, "", str(e))


def systemctl(scope, *args, timeout=90):
    """systemctl for scope 'user' or 'system'. Changing system units goes through pkexec."""
    cmd = ["systemctl"] + (["--user"] if scope == "user" else []) + list(args)
    changing = {"start", "stop", "restart", "reload", "enable", "disable", "mask", "unmask",
                "kill", "reset-failed", "daemon-reload"}
    if scope == "system" and args and args[0] in changing and os.geteuid() != 0:
        cmd = ["pkexec"] + cmd  # shows the system polkit password prompt
    return run(cmd, timeout)


# --------------------------------------------------------------------------- background tasks

class _TaskBridge(QObject):
    """Single GUI-thread dispatcher for background tasks (avoids per-task QRunnable/QObject leaks)."""
    finished = Signal(int, bool, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.finished.connect(self._deliver, Qt.QueuedConnection)

    def _deliver(self, tid, ok, payload):
        entry = _PENDING.pop(tid, None)
        if entry is None:
            return
        done, failed = entry
        cb = done if ok else failed
        if cb is not None:
            cb(payload)


_TASK_IDS = itertools.count(1)
_PENDING = {}     # tid -> (done, failed)
_BRIDGE = None
_EXECUTOR = None


def _get_bridge():
    global _BRIDGE
    app = QCoreApplication.instance()
    if _BRIDGE is None:
        _BRIDGE = _TaskBridge(app)
        if app is not None:
            app.destroyed.connect(_reset_bridge)
    return _BRIDGE


def _reset_bridge():
    global _BRIDGE
    _BRIDGE = None
    _PENDING.clear()


def _get_executor():
    global _EXECUTOR
    if _EXECUTOR is None:
        _EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="tm-worker")
    return _EXECUTOR


def shutdown_tasks():
    global _EXECUTOR
    _PENDING.clear()
    ex, _EXECUTOR = _EXECUTOR, None
    if ex is not None:
        ex.shutdown(wait=False, cancel_futures=True)


def run_task(fn, *args, done=None, failed=None, **kwargs):
    """Run fn in the background. done(result) / failed(msg) are called on the GUI thread."""
    bridge = _get_bridge()
    tid = next(_TASK_IDS)
    _PENDING[tid] = (done, failed)

    def _worker():
        try:
            res, ok = fn(*args, **kwargs), True
        except Exception as e:  # noqa: BLE001 - report anything to the UI instead of dying
            res, ok = f"{type(e).__name__}: {e}", False
        try:
            bridge.finished.emit(tid, ok, res)
        except RuntimeError:
            _PENDING.pop(tid, None)  # app/bridge already destroyed

    return _get_executor().submit(_worker)


# --------------------------------------------------------------------------- formatting

def fmt_bytes(n, digits=1):
    """1536 -> '1.5 KB', like Windows (binary units, Windows-style names)."""
    if n is None:
        return ""
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            if unit == "B":
                return f"{n:.0f} B"
            return f"{n:.{digits}f} {unit}"
        n /= 1024
    return ""


def fmt_mem(n):
    """Process memory column: Windows shows MB with one decimal, e.g. '123.4 MB'."""
    if n is None:
        return ""
    mb = n / 2**20
    if mb >= 1024 * 10:
        return f"{mb / 1024:.1f} GB"
    return f"{mb:,.1f} MB"


def fmt_rate(bps):
    """Disk column: '0 MB/s', '1.2 MB/s', '0.1 MB/s' (Windows style)."""
    if not bps:
        return "0 MB/s"
    mb = bps / 2**20
    return f"{mb:.1f} MB/s" if mb < 100 else f"{mb:.0f} MB/s"


def fmt_bits(bps):
    """Network column: bytes/s in, '0 Mbps' / '0.1 Mbps' / '120 Kbps' out (Windows style)."""
    if not bps:
        return "0 Mbps"
    bits = bps * 8
    if bits < 1e6:
        return f"{bits / 1e3:.0f} Kbps"
    if bits < 1e9:
        return f"{bits / 1e6:.1f} Mbps"
    return f"{bits / 1e9:.2f} Gbps"


def fmt_pct(p, digits=0):
    if p is None:
        return ""
    return f"{p:.{digits}f}%"


def fmt_duration(seconds):
    """Uptime like Windows: '2:05:13:42' (days:hours:minutes:seconds)."""
    seconds = int(seconds or 0)
    d, rem = divmod(seconds, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    return f"{d}:{h:02d}:{m:02d}:{s:02d}"


def fmt_hms(seconds):
    """CPU time like Windows details: '0:01:23' (hours:minutes:seconds)."""
    seconds = int(seconds or 0)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}"


def fmt_ghz(mhz):
    return f"{mhz / 1000:.2f} GHz" if mhz else ""


# --------------------------------------------------------------------------- colors

# Windows 11 Task Manager accent colors per resource (used for graphs).
ACCENT = {
    "cpu": QColor("#1a73e8"),     # blue
    "memory": QColor("#8e44ad"),  # purple
    "swap": QColor("#b25fd1"),
    "disk": QColor("#2e9d4f"),    # green
    "network": QColor("#c26a00"),  # orange-brown
    "gpu": QColor("#16a3a3"),     # teal
}

STATUS_COLORS = {"good": "#2e9d4f", "busy": "#d98b00", "bad": "#d0342c", "off": "#8a8a8a"}


# Themes may replace these (see tm/themes); keys: "light" and "dark" -> ((r,g,b) low, (r,g,b) high).
HEAT_RAMP = {
    "light": ((0xff, 0xf4, 0xc4), (0xff, 0xa8, 0x3a)),  # Windows: pale yellow -> orange
    "dark": ((0x3b, 0x3a, 0x2a), (0x8a, 0x5a, 0x00)),
}
DEFAULT_HEAT_RAMP = dict(HEAT_RAMP)
DEFAULT_ACCENT = dict(ACCENT)
DEFAULT_STATUS_COLORS = dict(STATUS_COLORS)


def heat_color(fraction, dark=False):
    """Windows-style yellow cell shading for 'hot' values. fraction 0..1 -> QColor.

    0 -> very pale yellow, 1 -> orange. In dark themes the shades are darker. Themes can change
    the ramp through HEAT_RAMP.
    """
    f = max(0.0, min(1.0, fraction or 0.0))
    lo, hi = HEAT_RAMP["dark" if dark else "light"]
    return QColor(*[int(a + (b - a) * f) for a, b in zip(lo, hi)])


def is_dark(widget=None):
    from PySide6.QtWidgets import QApplication
    pal = (widget.palette() if widget else QApplication.palette())
    return pal.window().color().lightness() < 128


# --------------------------------------------------------------------------- widgets

def page_header(title, *widgets):
    """Windows 11 page header: big bold title on the left, command buttons on the right.

    Pass QPushButton/QToolButton widgets (or None for a stretch-free gap). Returns a QWidget.
    """
    w = QWidget()
    lay = QHBoxLayout(w)
    lay.setContentsMargins(4, 4, 4, 8)
    lbl = QLabel(title)
    f = lbl.font()
    f.setPointSizeF(f.pointSizeF() * 1.45)
    f.setWeight(QFont.DemiBold)
    lbl.setFont(f)
    lbl.setObjectName("pageTitle")
    lay.addWidget(lbl)
    lay.addStretch(1)
    for wd in widgets:
        if wd is not None:
            lay.addWidget(wd)
    w.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
    return w


def command_button(text, icon_name=None, tooltip=None, slot=None):
    """A flat Windows-11 command-bar button with a theme icon and text."""
    from PySide6.QtWidgets import QToolButton
    b = QToolButton()
    b.setText(text)
    if icon_name:
        b.setIcon(icon(icon_name))
    b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
    b.setAutoRaise(True)
    if tooltip:
        b.setToolTip(tooltip)
    if slot:
        b.clicked.connect(slot)
    return b


def icon(*names):
    """First available theme icon among names (falls back to empty icon)."""
    for n in names:
        if n and QIcon.hasThemeIcon(n):
            return QIcon.fromTheme(n)
    return QIcon.fromTheme(names[0]) if names else QIcon()


def setup_tree(view: QTreeView, root_decorated=False):
    """Common look for table-like tree views (Windows list style)."""
    view.setRootIsDecorated(root_decorated)
    view.setUniformRowHeights(True)
    view.setAlternatingRowColors(False)
    view.setSortingEnabled(True)
    view.setSelectionBehavior(QAbstractItemView.SelectRows)
    view.setSelectionMode(QAbstractItemView.ExtendedSelection)
    view.setEditTriggers(QAbstractItemView.NoEditTriggers)
    view.setContextMenuPolicy(Qt.CustomContextMenu)
    view.header().setSectionsMovable(True)
    view.header().setStretchLastSection(False)
    view.header().setSectionResizeMode(QHeaderView.Interactive)
    view.setAllColumnsShowFocus(True)


def confirm(parent, title, text, ok_text="OK", informative=None, icon_kind=QMessageBox.Warning,
            default_cancel=True):
    """Yes/Cancel dialog. Returns True if the user pressed ok_text."""
    box = QMessageBox(icon_kind, title or APP_NAME, text, QMessageBox.Ok | QMessageBox.Cancel, parent)
    box.button(QMessageBox.Ok).setText(ok_text)
    if informative:
        box.setInformativeText(informative)
    box.setDefaultButton(QMessageBox.Cancel if default_cancel else QMessageBox.Ok)
    return box.exec() == QMessageBox.Ok


# --------------------------------------------------------------------------- .desktop files

_DESKTOP_CACHE = {}
_CACHE_LIMIT = 512


def _cache_put(cache, key, value, limit=_CACHE_LIMIT):
    if len(cache) >= limit:
        cache.pop(next(iter(cache)))
    cache[key] = value


def xdg_data_dirs():
    home = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    dirs = [home] + (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    dirs += ["/var/lib/flatpak/exports/share", os.path.expanduser("~/.local/share/flatpak/exports/share")]
    seen, out = set(), []
    for d in dirs:
        if d and d not in seen:
            seen.add(d)
            out.append(d)
    return out


def read_desktop_file(path):
    """Parse a .desktop file's [Desktop Entry] group into a dict (raw string values)."""
    cp = configparser.RawConfigParser(interpolation=None, strict=False)
    cp.optionxform = str
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            cp.read_file(f)
    except (OSError, configparser.Error):
        return {}
    return dict(cp["Desktop Entry"]) if cp.has_section("Desktop Entry") else {}


def find_desktop_entry(app_id):
    """Look up an application id ('org.kde.dolphin', 'firefox') -> dict(name, icon, path, exec) or None."""
    if app_id in _DESKTOP_CACHE:
        return _DESKTOP_CACHE[app_id]
    result = None
    candidates = [app_id, app_id.lower()]
    for d in xdg_data_dirs():
        for c in candidates:
            p = os.path.join(d, "applications", c + ".desktop")
            if os.path.isfile(p):
                e = read_desktop_file(p)
                if e:
                    result = {"name": e.get("Name") or app_id, "icon": e.get("Icon") or "",
                              "path": p, "exec": e.get("Exec", ""), "comment": e.get("Comment", "")}
                    break
        if result:
            break
    _cache_put(_DESKTOP_CACHE, app_id, result)
    return result


_ICON_SIZES = ["scalable", "48x48", "64x64", "32x32", "128x128", "256x256", "24x24", "22x22", "16x16"]
_APP_ICON_CACHE = {}


def _icon_files(name):
    """Find app icon files in hicolor / pixmaps (when the theme lookup misses it)."""
    files = []
    for d in xdg_data_dirs():
        base = os.path.join(d, "icons", "hicolor")
        if not os.path.isdir(base):
            continue
        for size in _ICON_SIZES:
            for ext in (".svg", ".png"):
                p = os.path.join(base, size, "apps", name + ext)
                if os.path.isfile(p):
                    files.append(p)
        if files:
            return files
    for ext in (".svg", ".png", ".xpm"):
        p = os.path.join("/usr/share/pixmaps", name + ext)
        if os.path.isfile(p):
            return [p]
    return []


def clear_icon_cache():
    """Drop cached QIcons (call when switching icon theme, e.g. breeze <-> breeze-dark)."""
    _APP_ICON_CACHE.clear()


def app_icon(icon_name, fallback="application-x-executable"):
    """QIcon from a .desktop Icon= value (theme name or absolute path), cached."""
    fb = fallback if isinstance(fallback, tuple) else (fallback,)
    key = (icon_name or "", fb)
    ic = _APP_ICON_CACHE.get(key)
    if ic is not None:
        return ic
    ic = None
    if icon_name:
        if os.path.isabs(icon_name) and os.path.exists(icon_name):
            ic = QIcon(icon_name)
        elif QIcon.hasThemeIcon(icon_name):
            ic = QIcon.fromTheme(icon_name)
        else:
            files = _icon_files(icon_name)
            if files:
                ic = QIcon()
                for f in files:
                    ic.addFile(f)
    if ic is None or ic.isNull():
        ic = icon(*fb)
    _cache_put(_APP_ICON_CACHE, key, ic)
    return ic
