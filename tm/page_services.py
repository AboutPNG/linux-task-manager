"""Services page: systemd services of the user session and of the system, like Windows' Services tab.

Non-GUI helpers (run on worker threads, also used by page_startup):
    unit_dirs(scope), find_unit_file(scope, unit), parse_unit_file(path)
    systemctl_json(scope, *args)          -> parsed --output=json list ([] on error)
    load_services(scope)                  -> {unit: info dict}   (full list, incl. stopped units)
    runtime_state(scope)                  -> {unit: (active, sub, pid)} (cheap, for periodic refresh)
    unit_warning(unit)                    -> strong warning text for important units, or None
"""
import json
import os
import shutil
import time

from PySide6.QtCore import QItemSelectionModel, QSortFilterProxyModel, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontDatabase, QGuiApplication, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QMenu, QMessageBox, QPlainTextEdit,
    QTreeView, QVBoxLayout, QWidget,
)

from . import common
from .common import STATUS_COLORS, command_button, icon, page_header, run_task, setup_tree

try:
    from .actions import PROTECTED_SERVICES
except Exception:  # noqa: BLE001
    PROTECTED_SERVICES = {}

# --------------------------------------------------------------------------- unit files

HOME = os.path.expanduser("~")


def unit_dirs(scope):
    if scope == "user":
        cfg = os.environ.get("XDG_CONFIG_HOME") or os.path.join(HOME, ".config")
        data = os.environ.get("XDG_DATA_HOME") or os.path.join(HOME, ".local/share")
        rt = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
        return [os.path.join(cfg, "systemd/user"), "/etc/systemd/user", os.path.join(rt, "systemd/user"),
                os.path.join(data, "systemd/user"), "/usr/local/lib/systemd/user", "/usr/lib/systemd/user"]
    return ["/etc/systemd/system", "/run/systemd/system", "/usr/local/lib/systemd/system",
            "/usr/lib/systemd/system"]


def find_unit_file(scope, unit):
    """Path of the unit's file (first one in systemd's search order), or ''."""
    names = [unit]
    if "@" in unit and not unit.split("@", 1)[1].startswith("."):
        names.append(unit.split("@", 1)[0] + "@." + unit.rsplit(".", 1)[-1])  # foo@bar.service -> foo@.service
    for n in names:
        for d in unit_dirs(scope):
            p = os.path.join(d, n)
            if os.path.isfile(p):
                return p
    return ""


def parse_unit_file(path):
    """{section: {key: [values...]}} from a systemd unit file (textual, never raises)."""
    out, sec, pending = {}, None, ""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return out
    for raw in lines:
        line = pending + raw.strip()
        pending = ""
        if line.endswith("\\"):
            pending = line[:-1] + " "
            continue
        if not line or line[0] in "#;":
            continue
        if line.startswith("[") and line.endswith("]"):
            sec = line[1:-1]
            out.setdefault(sec, {})
        elif "=" in line and sec:
            k, v = line.split("=", 1)
            out[sec].setdefault(k.strip(), []).append(v.strip())
    return out


def unit_value(parsed, section, key, default=""):
    vals = parsed.get(section, {}).get(key)
    return vals[-1] if vals else default


def systemctl_json(scope, *args):
    r = common.run(["systemctl"] + (["--user"] if scope == "user" else []) + list(args)
                   + ["--output=json", "--no-pager"], timeout=20)
    if r.returncode != 0 and not r.stdout.strip():
        return []
    try:
        data = json.loads(r.stdout or "[]")
        return data if isinstance(data, list) else []
    except ValueError:
        return []


def main_pids(scope):
    """{unit: MainPID} for active services (one cheap `systemctl show` call)."""
    r = common.run(["systemctl"] + (["--user"] if scope == "user" else []) +
                   ["show", "-p", "Id,MainPID", "--no-pager", "*.service"], timeout=15)
    out, uid = {}, None
    for line in r.stdout.splitlines():
        if line.startswith("Id="):
            uid = line[3:]
        elif line.startswith("MainPID=") and uid:
            try:
                pid = int(line[8:])
            except ValueError:
                pid = 0
            if pid:
                out[uid] = pid
    return out


def runtime_state(scope):
    """{unit: (active, sub, pid)} - list-units --all + show MainPID (two quick calls)."""
    pids = main_pids(scope)
    out = {}
    for u in systemctl_json(scope, "list-units", "--all", "--type=service"):
        name = u.get("unit", "")
        out[name] = (u.get("active", ""), u.get("sub", ""), pids.get(name, 0))
    return out


def _hidden_user_unit(name, file_state):
    """Running app windows are transient/generated app-*.service units: they are apps, not services."""
    return name.startswith("app-") and file_state in ("transient", "generated", "")


def load_services(scope):
    """Full list: loaded units + installed unit files that are not loaded. {unit: info}."""
    files = {f.get("unit_file", ""): f for f in systemctl_json(scope, "list-unit-files", "--type=service")}
    units = systemctl_json(scope, "list-units", "--all", "--type=service")
    pids = main_pids(scope)
    out = {}
    for u in units:
        name = u.get("unit", "")
        if not name.endswith(".service"):
            continue
        fstate = (files.get(name) or {}).get("state") or ""
        if u.get("load") == "not-found" and u.get("active") in ("inactive", ""):
            continue  # referenced somewhere but not installed
        if scope == "user" and _hidden_user_unit(name, fstate):
            continue
        out[name] = {"unit": name, "scope": scope, "description": u.get("description") or name,
                     "load": u.get("load", ""), "active": u.get("active", ""), "sub": u.get("sub", ""),
                     "pid": pids.get(name, 0), "file_state": fstate or ("masked" if u.get("load") == "masked" else "")}
    for name, f in files.items():
        if name in out or not name.endswith(".service") or name.endswith("@.service"):
            continue  # templates (foo@.service) are not runnable on their own
        state = f.get("state") or ""
        if state in ("alias", "transient", "generated") or (scope == "user" and _hidden_user_unit(name, state)):
            continue
        path = find_unit_file(scope, name)
        desc = unit_value(parse_unit_file(path), "Unit", "Description") if path else ""
        out[name] = {"unit": name, "scope": scope, "description": desc or name, "load": "",
                     "active": "inactive", "sub": "dead", "pid": 0, "file_state": state}
    return out


def load_all():
    t0 = time.monotonic()
    res = {}
    for scope in ("user", "system"):
        for name, info in load_services(scope).items():
            res[(scope, name)] = info
    return res, time.monotonic() - t0


def runtime_all():
    return {scope: runtime_state(scope) for scope in ("user", "system")}


# --------------------------------------------------------------------------- texts

STATUS_TEXT = {"active": "Running", "reloading": "Running", "inactive": "Stopped", "failed": "Failed",
               "activating": "Starting", "deactivating": "Stopping", "maintenance": "Running",
               "refreshing": "Running"}
# looked up in STATUS_COLORS when painting, so the colors follow the current theme
STATUS_KIND = {"Running": "good", "Failed": "bad", "Starting": "busy", "Stopping": "busy"}
STARTUP_TEXT = {
    "enabled": "Automatic", "enabled-runtime": "Automatic (this boot only)", "linked": "Automatic (linked)",
    "linked-runtime": "Automatic (linked)", "disabled": "Manual", "static": "Manual (static)",
    "indirect": "Manual (trigger start)", "masked": "Disabled", "masked-runtime": "Disabled (this boot only)",
    "generated": "Automatic (generated)", "transient": "Manual (temporary)", "alias": "Alias",
    "bad": "Broken", "": "—",
}

CRITICAL_PREFIXES = ("dbus", "systemd-", "networkmanager", "sddm", "display-manager", "polkit", "pipewire",
                     "wireplumber", "plasma-", "user@", "getty@", "xdg-desktop-portal", "udisks2", "upower",
                     "kwin", "ksmserver", "kded")


def unit_warning(unit):
    """Strong warning for units the owner relies on or the desktop/system needs, else None."""
    if unit in PROTECTED_SERVICES:
        return (f"{unit} is {PROTECTED_SERVICES[unit]}. Programs that use it will stop working "
                "until it runs again.")
    low = unit.lower()
    if low.startswith(CRITICAL_PREFIXES) or low in ("dbus.service", "polkit.service"):
        return (f"{unit} is an important part of the system or of your desktop session. Stopping it can "
                "freeze the screen, cut the sound or the network, or log you out.")
    return None


def status_text(active):
    return STATUS_TEXT.get(active, (active or "Stopped").capitalize())


# --------------------------------------------------------------------------- log dialog

class LogDialog(QDialog):
    """Shows `journalctl [--user] -u <unit> -n 200`, loaded in the background."""

    def __init__(self, scope, unit, parent=None):
        super().__init__(parent)
        self.scope, self.unit = scope, unit
        self.setWindowTitle(f"Log - {unit}")
        self.setWindowIcon(icon("text-x-log", "utilities-log-viewer", "document-preview"))
        self.resize(900, 560)
        lay = QVBoxLayout(self)
        self.info = QLabel(f"Last 200 log lines of <b>{unit}</b> ({'your user' if scope == 'user' else 'system'})")
        lay.addWidget(self.info)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.text.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.text.setPlainText("Loading…")
        lay.addWidget(self.text, 1)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        rb = bb.addButton("Refresh", QDialogButtonBox.ActionRole)
        rb.setIcon(icon("view-refresh"))
        rb.clicked.connect(self.load)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.load()

    @staticmethod
    def command(scope, unit):
        return ["journalctl"] + (["--user"] if scope == "user" else []) + \
            ["-u", unit, "-n", "200", "--no-pager", "-o", "short-iso"]

    def load(self):
        def work():
            r = common.run(self.command(self.scope, self.unit), timeout=20)
            txt = (r.stdout or "").rstrip()
            if not txt or txt.startswith("-- No entries --"):
                txt = (txt + "\n" if txt else "") + ((r.stderr or "").strip() or "No log entries.")
                if self.scope == "system":
                    txt += ("\n\nNote: some system logs are only visible to administrators "
                            "(members of the 'wheel' or 'systemd-journal' group).")
            return txt

        def done(txt):
            try:
                self.text.setPlainText(txt)
                sb = self.text.verticalScrollBar()
                sb.setValue(sb.maximum())
            except RuntimeError:
                pass
        run_task(work, done=done, failed=lambda e: self.text.setPlainText(e))


# --------------------------------------------------------------------------- model / filter

COLS = ["Name", "PID", "Description", "Status", "Group", "Startup type"]
C_NAME, C_PID, C_DESC, C_STATUS, C_GROUP, C_START = range(6)
KEY_ROLE = Qt.UserRole + 1
SORT_ROLE = Qt.UserRole + 2


class ServiceFilter(QSortFilterProxyModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.text = ""
        self.mode = "all"
        self.setSortRole(SORT_ROLE)
        self.setSortCaseSensitivity(Qt.CaseInsensitive)

    def set_text(self, t):
        self.text = (t or "").strip().lower()
        self.invalidateFilter()

    def set_mode(self, m):
        self.mode = m
        self.invalidateFilter()

    def filterAcceptsRow(self, row, parent):
        m = self.sourceModel()
        key = m.index(row, C_NAME, parent).data(KEY_ROLE)
        if not key:
            return True
        if self.mode == "running" and m.index(row, C_STATUS, parent).data() != "Running":
            return False
        if self.mode in ("user", "system") and key[0] != self.mode:
            return False
        if self.text:
            hay = " ".join(str(m.index(row, c, parent).data() or "") for c in (C_NAME, C_PID, C_DESC))
            return self.text in hay.lower()
        return True


# --------------------------------------------------------------------------- page

class Page(QWidget):
    title = "Services"
    icon_name = "preferences-system-services"
    searchable = True

    RUNTIME_EVERY = 3.0  # seconds between cheap status refreshes while visible

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.data = {}           # (scope, unit) -> info
        self.rows = {}           # (scope, unit) -> [QStandardItem per column]
        self.loading = False
        self._reload_queued = False
        self.loaded = False
        self.runtime_pending = False
        self.last_runtime = 0.0
        self.pending_unit = None
        self.busy = 0            # running start/stop/... tasks

        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 4, 8, 4)
        self.b_start = command_button("Start", "media-playback-start", "Start the selected service",
                                      lambda: self.act("start"))
        self.b_stop = command_button("Stop", "media-playback-stop", "Stop the selected service",
                                     lambda: self.act("stop"))
        self.b_restart = command_button("Restart", "view-refresh", "Restart the selected service",
                                        lambda: self.act("restart"))
        self.manager = self.find_manager()
        self.b_open = command_button("Open Services", "preferences-system-services",
                                     "Open an external services manager", self.open_manager)
        self.b_open.setVisible(bool(self.manager))
        self.b_refresh = command_button("Refresh", "view-refresh", "Reload the list of services", self.reload)
        lay.addWidget(page_header(self.title, self.b_start, self.b_stop, self.b_restart, self.b_open,
                                  self.b_refresh))

        bar = QHBoxLayout()
        bar.setContentsMargins(4, 0, 4, 4)
        bar.addWidget(QLabel("Show:"))
        self.mode = QComboBox()
        for text, key in (("All services", "all"), ("Running", "running"), ("User services", "user"),
                          ("System services", "system")):
            self.mode.addItem(text, key)
        self.mode.currentIndexChanged.connect(lambda: (self.proxy.set_mode(self.mode.currentData()),
                                                       self.update_count()))
        bar.addWidget(self.mode)
        bar.addStretch(1)
        self.count = QLabel("Loading services…")
        self.count.setEnabled(False)
        bar.addWidget(self.count)
        lay.addLayout(bar)

        self.model = QStandardItemModel(0, len(COLS), self)
        self.model.setHorizontalHeaderLabels(COLS)
        self.proxy = ServiceFilter(self)
        self.proxy.setSourceModel(self.model)
        self.view = QTreeView()
        self.view.setModel(self.proxy)
        setup_tree(self.view)
        self.view.sortByColumn(C_NAME, Qt.AscendingOrder)
        for c, w in zip(range(len(COLS)), (250, 65, 330, 80, 65, 160)):
            self.view.setColumnWidth(c, w)
        self.view.customContextMenuRequested.connect(self.context_menu)
        self.view.selectionModel().selectionChanged.connect(self.update_buttons)
        self.view.doubleClicked.connect(lambda _i: self.show_log())
        lay.addWidget(self.view, 1)
        self.update_buttons()
        # preload shortly after start-up so the page is ready when first opened
        QTimer.singleShot(1500, self, self._preload)

    def _preload(self):
        if not self.loaded and not self.loading:
            self.reload()

    # ---- external manager
    @staticmethod
    def find_manager():
        for cmd in (["systemdgenie"], ["sysd-manager"], ["systemd-manager"]):
            if shutil.which(cmd[0]):
                return cmd
        kcm_dirs = ["/usr/lib/qt6/plugins/plasma/kcms/systemsettings", "/usr/lib/qt/plugins/plasma/kcms/systemsettings"]
        for d in kcm_dirs:
            if os.path.exists(os.path.join(d, "kcm_systemd.so")) and shutil.which("kcmshell6"):
                return ["kcmshell6", "kcm_systemd"]
        return None

    def open_manager(self):
        from PySide6.QtCore import QProcess
        if not QProcess.startDetached(self.manager[0], self.manager[1:]):
            self.ctx.status(f"Could not open {self.manager[0]}")

    # ---- contract
    def on_shown(self):
        if not self.loaded and not self.loading:
            self.reload()

    def on_snapshot(self, snap):
        win = self.window()
        if not self.isVisible() or (win is not None and win.isMinimized()) or not self.loaded \
                or self.loading or self.runtime_pending:
            return
        if time.monotonic() - self.last_runtime >= self.RUNTIME_EVERY:
            self.refresh_runtime()

    def set_filter(self, text):
        self.proxy.set_text(text)
        self.update_count()

    def select_unit(self, unit):
        if not self.loaded:
            self.pending_unit = unit
            if not self.loading:
                self.reload()
            return
        keys = [k for k in self.rows if k[1] == unit]
        if not keys and not unit.endswith(".service"):
            keys = [k for k in self.rows if k[1] == unit + ".service"]
        if not keys:
            self.ctx.status(f"Service {unit} was not found")
            return
        key = sorted(keys, key=lambda k: k[0] != "user")[0]  # prefer the user unit
        src = self.model.indexFromItem(self.rows[key][C_NAME])
        idx = self.proxy.mapFromSource(src)
        if not idx.isValid():  # hidden by the filter combo: show everything
            self.mode.setCurrentIndex(0)
            idx = self.proxy.mapFromSource(src)
        if not idx.isValid():
            self.ctx.status(f"{unit} is hidden by the search text")
            return
        self.view.selectionModel().clearSelection()
        self.view.setCurrentIndex(idx)
        self.view.scrollTo(idx, QTreeView.PositionAtCenter)
        self.view.setFocus()

    # ---- loading
    def reload(self):
        if self.loading:
            self._reload_queued = True
            return
        self._reload_queued = False
        self.loading = True
        self.count.setText("Loading services…")
        run_task(load_all, done=self.on_loaded, failed=self.on_load_failed)

    def on_load_failed(self, msg):
        self.loading = False
        self.count.setText("Could not read the services")
        self.ctx.status(f"Services: {msg}")
        if self._reload_queued:
            self._reload_queued = False
            self.reload()

    def on_loaded(self, result):
        data, _secs = result
        self.loading = False
        self.loaded = True
        self.last_runtime = time.monotonic()
        selected = set(self.selected_keys())
        current = self.view.currentIndex()
        cur_key = current.sibling(current.row(), C_NAME).data(KEY_ROLE) if current.isValid() else None
        scroll = self.view.verticalScrollBar().value()

        self.data = data
        self.view.setSortingEnabled(False)
        self.model.removeRows(0, self.model.rowCount())
        self.rows = {}
        bold = QFont(self.font())
        bold.setBold(True)
        for key, info in data.items():
            items = [QStandardItem() for _ in COLS]
            items[C_NAME].setData(key, KEY_ROLE)
            items[C_NAME].setIcon(icon("preferences-system-services" if key[0] == "system" else "user-identity",
                                       "system-run"))
            items[C_NAME].setText(info["unit"])
            items[C_NAME].setData(info["unit"].lower(), SORT_ROLE)
            items[C_NAME].setToolTip(info["unit"])
            items[C_DESC].setText(info["description"])
            items[C_DESC].setData(info["description"].lower(), SORT_ROLE)
            items[C_DESC].setToolTip(info["description"])
            grp = "User" if key[0] == "user" else "System"
            items[C_GROUP].setText(grp)
            items[C_GROUP].setData(grp, SORT_ROLE)
            st = STARTUP_TEXT.get(info["file_state"], info["file_state"].capitalize())
            items[C_START].setText(st)
            items[C_START].setData(st, SORT_ROLE)
            items[C_START].setToolTip(f"systemd state: {info['file_state'] or 'unknown'}")
            if key[1] in PROTECTED_SERVICES:
                items[C_NAME].setFont(bold)
            self.rows[key] = items
            self.set_runtime(key, info["active"], info["sub"], info["pid"])
            self.model.appendRow(items)
        self.view.setSortingEnabled(True)

        sel = self.view.selectionModel()
        for key in selected:
            if key in self.rows:
                idx = self.proxy.mapFromSource(self.model.indexFromItem(self.rows[key][C_NAME]))
                if idx.isValid():
                    sel.select(idx, QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
        if cur_key in self.rows:
            idx = self.proxy.mapFromSource(self.model.indexFromItem(self.rows[cur_key][C_NAME]))
            sel.setCurrentIndex(idx, QItemSelectionModel.SelectionFlag.NoUpdate)
        self.view.verticalScrollBar().setValue(scroll)
        self.update_count()
        self.update_buttons()
        if self.pending_unit:
            u, self.pending_unit = self.pending_unit, None
            self.select_unit(u)
        if self._reload_queued:
            self._reload_queued = False
            self.reload()

    def set_runtime(self, key, active, sub, pid):
        items = self.rows[key]
        info = self.data[key]
        info.update(active=active, sub=sub, pid=pid)
        st = status_text(active)
        if items[C_STATUS].text() != st:
            items[C_STATUS].setText(st)
            items[C_STATUS].setData(st, SORT_ROLE)
            kind = STATUS_KIND.get(st)
            col = STATUS_COLORS[kind] if kind else None
            items[C_STATUS].setForeground(QColor(col) if col else self.palette().text())
        items[C_STATUS].setToolTip(f"{active} ({sub})" if sub else active)
        ptxt = str(pid) if pid else ""
        if items[C_PID].text() != ptxt:
            items[C_PID].setText(ptxt)
            items[C_PID].setData(pid or -1, SORT_ROLE)
            items[C_PID].setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)

    def refresh_runtime(self):
        self.runtime_pending = True
        self.last_runtime = time.monotonic()
        run_task(runtime_all, done=self.on_runtime, failed=lambda _e: setattr(self, "runtime_pending", False))

    def on_runtime(self, states):
        self.runtime_pending = False
        self.last_runtime = time.monotonic()
        if self.loading:
            return
        new_units = False
        for key in self.rows:
            scope, unit = key
            st = states.get(scope, {})
            if unit in st:
                self.set_runtime(key, *st[unit])
            else:  # unloaded after stopping
                self.set_runtime(key, "inactive", "dead", 0)
        for scope, st in states.items():
            for unit, (active, _sub, _pid) in st.items():
                if (scope, unit) not in self.rows and active in ("active", "activating", "failed") \
                        and not (scope == "user" and unit.startswith("app-")):
                    new_units = True
        if self.proxy.mode == "running":
            self.proxy.invalidateFilter()
        self.update_count()
        self.update_buttons()
        if new_units:
            self.reload()

    def update_count(self):
        if not self.loaded:
            return
        shown = self.proxy.rowCount()
        running = sum(1 for k in self.data.values() if k["active"] == "active")
        self.count.setText(f"{shown} of {len(self.data)} services shown · {running} running")

    # ---- selection
    def selected_keys(self):
        keys = []
        for idx in self.view.selectionModel().selectedRows(C_NAME):
            k = idx.data(KEY_ROLE)
            if k and k not in keys:
                keys.append(k)
        return keys

    def update_buttons(self, *_):
        keys = [k for k in self.selected_keys() if k in self.data]
        running = [k for k in keys if self.data[k]["active"] in ("active", "activating", "reloading")]
        self.b_start.setEnabled(bool(keys) and len(running) < len(keys))
        self.b_stop.setEnabled(bool(running))
        self.b_restart.setEnabled(bool(keys))

    # ---- actions
    VERBS = {"start": ("Start", "Starting", "started"), "stop": ("Stop", "Stopping", "stopped"),
             "restart": ("Restart", "Restarting", "restarted"),
             "enable": ("Enable", "Enabling", "will start automatically"),
             "disable": ("Disable", "Disabling", "will no longer start automatically")}

    def confirm_action(self, verb, keys):
        """Ask before stop/restart/disable. Returns True to go ahead."""
        if verb in ("start", "enable"):
            return True
        names = [k[1] for k in keys]
        label = self.VERBS[verb][0]
        warnings = [w for w in (unit_warning(n) for n in names) if w]
        what = names[0] if len(names) == 1 else f"{len(names)} services"
        if verb == "disable":
            text = (f"Stop {what} from starting automatically?\n\nIt keeps running now; this only changes "
                    "what happens at the next start-up or login.")
        elif verb == "stop":
            text = f"Do you want to stop {what}?"
        else:
            text = f"Do you want to restart {what}?"
        info = []
        if warnings:
            info.append("Warning: " + "\n\nWarning: ".join(warnings))
        if any(k[0] == "system" for k in keys):
            info.append("This is a system service, so you will be asked for your password.")
        if len(names) > 1:
            info.append("Services: " + ", ".join(names[:8]) + (" …" if len(names) > 8 else ""))
        return common.confirm(self.ctx.window or self, f"{label} service", text,
                              ok_text=label, informative="\n\n".join(info) or None,
                              icon_kind=QMessageBox.Critical if warnings else QMessageBox.Question)

    @staticmethod
    def run_action(verb, groups):
        """Worker: [(scope, units)] -> [(scope, units, returncode, message)]."""
        out = []
        for scope, units in groups:
            r = common.systemctl(scope, verb, *units)
            out.append((scope, units, r.returncode, ((r.stderr or "") + (r.stdout or "")).strip()))
        return out

    def act(self, verb, keys=None):
        keys = [k for k in (keys if keys is not None else self.selected_keys()) if k in self.data]
        if not keys:
            return
        if not self.confirm_action(verb, keys):
            return
        groups = []
        for scope in ("user", "system"):
            units = [k[1] for k in keys if k[0] == scope]
            if units:
                groups.append((scope, units))
        label, doing, done_word = self.VERBS[verb]
        what = keys[0][1] if len(keys) == 1 else f"{len(keys)} services"
        self.ctx.status(f"{doing} {what}…", 60000)
        self.busy += 1

        def done(results):
            self.busy -= 1
            msgs = []
            for scope, units, rc, msg in results:
                w = units[0] if len(units) == 1 else f"{len(units)} services"
                if rc == 0:
                    msgs.append(f"{w} {done_word}")
                elif scope == "system" and rc in (126, 127):
                    msgs.append(f"{label} {w}: cancelled (no administrator permission)")
                else:
                    first = (msg.splitlines() or [""])[0]
                    msgs.append(f"Could not {label.lower()} {w}: {first or f'error {rc}'}")
                    if verb in ("start", "restart") and len(units) == 1:
                        msgs[-1] += " (right-click → Show log for details)"
            self.ctx.status("; ".join(msgs), 10000)
            if verb in ("enable", "disable"):
                self.reload()
            else:
                self.refresh_runtime()
                QTimer.singleShot(1500, self.refresh_runtime)  # catch Starting -> Running

        def failed(msg):
            self.busy -= 1
            self.ctx.status(f"{label} failed: {msg}", 10000)
        return run_task(self.run_action, verb, groups, done=done, failed=failed)

    def show_log(self, key=None):
        keys = [key] if key else self.selected_keys()
        if not keys:
            return
        dlg = LogDialog(keys[0][0], keys[0][1], self.ctx.window or self)
        dlg.setAttribute(Qt.WA_DeleteOnClose)
        dlg.show()

    def context_menu(self, pos):
        keys = [k for k in self.selected_keys() if k in self.data]
        if not keys:
            return
        one = keys[0] if len(keys) == 1 else None
        info = self.data[one] if one else None
        m = QMenu(self)
        running = [k for k in keys if self.data[k]["active"] in ("active", "activating", "reloading")]
        a = m.addAction(icon("media-playback-start"), "Start", lambda: self.act("start", keys))
        a.setEnabled(len(running) < len(keys))
        a = m.addAction(icon("media-playback-stop"), "Stop", lambda: self.act("stop", keys))
        a.setEnabled(bool(running))
        m.addAction(icon("view-refresh"), "Restart", lambda: self.act("restart", keys))
        m.addSeparator()
        when = "login" if all(k[0] == "user" for k in keys) else "boot" if all(k[0] == "system" for k in keys) \
            else "boot/login"
        states = {self.data[k]["file_state"] for k in keys}
        a = m.addAction(icon("system-run", "dialog-ok-apply"), f"Enable at {when}", lambda: self.act("enable", keys))
        a.setEnabled(not states <= {"enabled", "static", "masked", "generated", "transient", "alias"})
        a = m.addAction(icon("dialog-cancel", "process-stop"), "Disable (don't start automatically)",
                        lambda: self.act("disable", keys))
        a.setEnabled(bool(states & {"enabled", "enabled-runtime", "linked", "indirect"}))
        m.addSeparator()
        if one:
            a = m.addAction(icon("view-list-details"), "Go to details",
                            lambda: self.ctx.goto("details", pid=info["pid"]))
            a.setEnabled(bool(info["pid"]))
            m.addAction(icon("text-x-log", "document-preview"), "Show log", lambda: self.show_log(one))
            path = find_unit_file(one[0], one[1])
            if path:
                from .actions import open_file_location
                m.addAction(icon("document-open-folder", "folder-open"), "Open file location",
                            lambda: open_file_location(path))
            from .actions import search_online
            m.addAction(icon("internet-web-browser", "edit-find"), "Search online",
                        lambda: search_online(one[1]))
        m.addAction(icon("edit-copy"), "Copy name",
                    lambda: QGuiApplication.clipboard().setText("\n".join(k[1] for k in keys)))
        m.exec(self.view.viewport().mapToGlobal(pos))
