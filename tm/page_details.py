"""Details page: the full flat process table, like the Windows 11 Task Manager 'Details' tab."""
import datetime

from PySide6.QtCore import QItemSelectionModel, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QTreeView, QVBoxLayout, QWidget

from . import actions
from ._table_model import (
    Col, KeyedTreeModel, SortFilterProxy, apply_column_defaults, cached_app_icon,
    install_header_menu, k_text, restore_header, save_header,
)
from .common import command_button, fmt_bits, fmt_bytes, fmt_hms, page_header, setup_tree

STATUS_TEXT = {
    "running": "Running", "sleeping": "Sleeping", "stopped": "Suspended", "tracing-stop": "Suspended",
    "zombie": "Zombie", "disk-sleep": "Disk sleep", "idle": "Idle", "dead": "Ended",
    "waking": "Running", "parked": "Idle", "locked": "Waiting", "waiting": "Waiting",
}
STATUS_TIP = {
    "Running": "Using the CPU right now",
    "Sleeping": "Waiting for something to do (this is normal)",
    "Suspended": "Frozen (stopped). Right-click and choose Resume to continue it",
    "Zombie": "Already ended; waiting for its parent program to collect it",
    "Disk sleep": "Waiting for the disk or another device",
    "Idle": "Idle kernel thread",
}

_PLATFORM = {}


def platform_of(p):
    """'64-bit' / '32-bit' from the ELF header of the executable (cached per path)."""
    if p.get("kernel_thread"):
        return "Kernel"
    exe = p.get("exe")
    if not exe:
        return ""
    v = _PLATFORM.get(exe)
    if v is None:
        v = ""
        try:
            with open(exe, "rb") as f:
                head = f.read(5)
            if head[:4] == b"\x7fELF":
                v = {1: "32-bit", 2: "64-bit"}.get(head[4], "")
        except OSError:
            pass
        if len(_PLATFORM) >= 512:
            _PLATFORM.pop(next(iter(_PLATFORM)))
        _PLATFORM[exe] = v
    return v


def _status(p):
    return STATUS_TEXT.get(p.get("status"), (p.get("status") or "").capitalize())


def _cmdline(p):
    c = p.get("cmdline") or []
    return " ".join(c) if c else (f"[{p['name']}]" if p.get("kernel_thread") else "")


def _description(p):
    return p.get("app_name") or p.get("description") or p.get("name", "")


def _icon(p):
    if p.get("app_icon"):
        return cached_app_icon(p["app_icon"])
    if p.get("kernel_thread"):
        return cached_app_icon("cpu")
    return cached_app_icon("")


def _started(p):
    ct = p.get("create_time")
    if not ct:
        return ""
    return datetime.datetime.fromtimestamp(ct).strftime("%Y-%m-%d %H:%M:%S")


def _num(key):
    return lambda p: float(p.get(key) or 0)


def _name_tip(p):
    parts = [p.get("name", "")]
    if p.get("app_name") and p["app_name"] != p.get("name"):
        parts.append(f"Part of: {p['app_name']}")
    if p.get("exe"):
        parts.append(p["exe"])
    if p.get("service"):
        parts.append(f"Service: {p['service']}")
    if p.get("kernel_thread"):
        parts.append("Kernel thread (part of Linux itself)")
    return "\n".join(parts)


COLUMNS = [
    Col("name", "Name", lambda p: p["name"], width=230, icon=_icon, tip=_name_tip),
    Col("pid", "PID", lambda p: str(p["pid"]), sort=_num("pid"), width=70, right=True),
    Col("status", "Status", _status, width=90, tip=lambda p: STATUS_TIP.get(_status(p))),
    Col("user", "User name", lambda p: p.get("username") or "", width=100),
    Col("cpu", "CPU", lambda p: f"{round(p.get('cpu') or 0):02d}", sort=_num("cpu"), width=50, right=True,
        header_tip="Percentage of all processor time used by the process",
        tip=lambda p: f"{p.get('cpu') or 0:.1f}% of all CPUs"),
    Col("mem", "Memory", lambda p: k_text(p.get("mem")), sort=_num("mem"), width=110, right=True,
        header_tip="Memory (active private working set): memory only this process uses "
                   "(resident memory minus shared)"),
    Col("threads", "Threads", lambda p: str(p.get("threads") or 0), sort=_num("threads"), width=65, right=True),
    Col("cmdline", "Command line", _cmdline, width=340, tip=_cmdline),
    Col("description", "Description", _description, width=180),
    # ---- optional columns (header right-click -> Select columns)
    Col("ppid", "Parent PID", lambda p: str(p.get("ppid", "")), sort=_num("ppid"), width=75, right=True,
        visible=False),
    Col("priority", "Priority", lambda p: actions.priority_name(p.get("nice")), sort=lambda p: -float(p.get("nice") or 0),
        width=95, visible=False, header_tip="Scheduling priority (from the nice value)"),
    Col("nice", "Nice", lambda p: "" if p.get("nice") is None else str(p["nice"]), sort=_num("nice"),
        width=50, right=True, visible=False, header_tip="Linux nice value: -20 (highest) to 19 (lowest)"),
    Col("base", "Base priority", lambda p: "" if p.get("nice") is None else str(20 + p["nice"]),
        sort=lambda p: 20.0 + (p.get("nice") or 0), width=90, right=True, visible=False,
        header_tip="Kernel priority (PR in top): 20 + nice; lower runs first"),
    Col("cpu_time", "CPU time", lambda p: fmt_hms(p.get("cpu_time")), sort=_num("cpu_time"), width=80,
        right=True, visible=False),
    Col("rss", "Working set (memory)", lambda p: k_text(p.get("rss")), sort=_num("rss"), width=110, right=True,
        visible=False, header_tip="Resident memory including shared pages (RSS)"),
    Col("vms", "Virtual memory", lambda p: k_text(p.get("vms")), sort=_num("vms"), width=110, right=True,
        visible=False),
    Col("shared", "Shared memory", lambda p: k_text(p.get("shared")), sort=_num("shared"), width=105,
        right=True, visible=False),
    Col("disk_read", "Disk read/s", lambda p: fmt_bytes(p.get("disk_read_rate") or 0) + "/s",
        sort=_num("disk_read_rate"), width=85, right=True, visible=False),
    Col("disk_write", "Disk write/s", lambda p: fmt_bytes(p.get("disk_write_rate") or 0) + "/s",
        sort=_num("disk_write_rate"), width=85, right=True, visible=False),
    Col("net", "Network", lambda p: fmt_bits(p.get("net_rate")), sort=_num("net_rate"), width=80, right=True,
        visible=False, header_tip="TCP traffic of your own processes"),
    Col("gpu", "GPU", lambda p: f"{round(p.get('gpu') or 0):02d}", sort=_num("gpu"), width=50, right=True,
        visible=False),
    Col("gpu_engine", "GPU engine", lambda p: p.get("gpu_engine") or "", width=110, visible=False),
    Col("gpu_mem", "Dedicated GPU memory", lambda p: k_text(p.get("gpu_mem")), sort=_num("gpu_mem"),
        width=110, right=True, visible=False),
    Col("fds", "Handles", lambda p: "" if p.get("fds") is None else str(p["fds"]),
        sort=lambda p: float(p.get("fds") or -1), width=65, right=True, visible=False,
        header_tip="Open files and sockets (only visible for your own processes)"),
    Col("exe", "Image path name", lambda p: p.get("exe") or "", width=260, visible=False),
    Col("cgroup", "Control group", lambda p: p.get("cgroup") or "", width=260, visible=False),
    Col("unit", "Service/unit", lambda p: p.get("service") or p.get("unit") or "", width=180, visible=False),
    Col("started", "Started", _started, sort=_num("create_time"), width=140, visible=False),
    Col("terminal", "Terminal", lambda p: (p.get("terminal") or "").replace("/dev/", ""), width=70,
        visible=False),
    Col("platform", "Platform", platform_of, width=70, visible=False),
]


class Page(QWidget):
    title = "Details"
    icon_name = "view-list-details"
    searchable = True

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.snap = None
        self.dirty = False
        self.filter_text = ""
        self.pending_pid = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 4)
        self.run_btn = command_button("Run new task", "system-run", "Start a program (Ctrl+N)",
                                      lambda: ctx.window.run_new_task() if ctx.window else None)
        self.end_btn = command_button("End task", "process-stop", "Ask the selected processes to close (Del)",
                                      self.end_selected)
        self.props_btn = command_button("Properties", "document-properties", "Show details of the process",
                                        self.show_properties)
        lay.addWidget(page_header(self.title, self.run_btn, self.end_btn, self.props_btn))

        self.model = KeyedTreeModel(COLUMNS, self)
        self.proxy = SortFilterProxy(self.model, parent=self)
        self.view = QTreeView()
        setup_tree(self.view)
        self.view.setModel(self.proxy)
        apply_column_defaults(self.view, self.model)
        if not restore_header(self.view, self.model, "details"):
            self.view.sortByColumn(0, Qt.AscendingOrder)
        install_header_menu(self.view, self.model)
        self.view.customContextMenuRequested.connect(self.context_menu)
        self.view.doubleClicked.connect(lambda _i: self.show_properties())
        self.view.selectionModel().selectionChanged.connect(self.update_buttons)
        lay.addWidget(self.view, 1)

        for seq, mode in ((QKeySequence(Qt.Key_Delete), "end"),
                          (QKeySequence(Qt.SHIFT | Qt.Key_Delete), "kill")):
            sc = QShortcut(seq, self.view, lambda m=mode: self.end_selected(m))
            sc.setContext(Qt.WidgetWithChildrenShortcut)
        sc = QShortcut(QKeySequence(Qt.ALT | Qt.Key_Return), self.view, self.show_properties)
        sc.setContext(Qt.WidgetWithChildrenShortcut)
        self.update_buttons()

    # ---- data
    def on_snapshot(self, snap):
        self.snap = snap
        win = self.window()
        if not self.isVisible() or (win is not None and win.isMinimized()):
            self.dirty = True
            return
        self.apply()

    def on_shown(self):
        if self.dirty and self.snap is not None:
            self.apply()

    def apply(self):
        self.dirty = False
        procs = self.snap["procs"]
        self.model.set_items([(pid, p, None) for pid, p in procs.items()])
        if self.pending_pid is not None and self.pending_pid in procs:
            pid, self.pending_pid = self.pending_pid, None
            self.select_pid(pid)
        self.update_buttons()

    # ---- search / navigation
    def set_filter(self, text):
        text = (text or "").strip().casefold()
        if text == self.filter_text:
            return
        self.filter_text = text
        if not text:
            self.proxy.set_predicate(None)
            return

        def match(node):
            p = node.row
            if text.isdigit() and str(p["pid"]).startswith(text):
                return True
            return (text in p["name"].casefold() or text in (p.get("username") or "").casefold()
                    or text in (p.get("app_name") or "").casefold()
                    or text in " ".join(p.get("cmdline") or ()).casefold())
        self.proxy.set_predicate(match)

    def select_pid(self, pid):
        if self.dirty and self.snap is not None:
            self.apply()
        src = self.model.index_for_path(pid)
        if not src.isValid():
            self.pending_pid = pid  # maybe a brand-new process: try again after the next snapshot
            self.ctx.refresh()
            return
        idx = self.proxy.mapFromSource(src)
        if not idx.isValid():  # hidden by the search filter
            self.ctx.status(f"PID {pid} is hidden by the search filter")
            return
        sm = self.view.selectionModel()
        sm.setCurrentIndex(idx, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
        self.view.scrollTo(idx, QTreeView.PositionAtCenter)
        self.view.setFocus()

    # ---- selection and actions
    def selected_procs(self):
        rows = self.view.selectionModel().selectedRows(0)
        out = []
        for idx in rows:
            node = self.proxy.node(idx)
            if node.row is not None:
                cur = self.snap["procs"].get(node.key) if self.snap else None
                out.append(cur or node.row)
        return out

    def update_buttons(self, *_):
        n = len(self.view.selectionModel().selectedRows(0))
        self.end_btn.setEnabled(n > 0)
        self.props_btn.setEnabled(n == 1)

    def end_selected(self, mode="end"):
        procs = self.selected_procs()
        if procs:
            actions.end_processes(self.ctx, procs, mode, self)

    def show_properties(self):
        procs = self.selected_procs()
        if len(procs) == 1:
            actions.PropertiesDialog(procs[0], self).exec()

    def context_menu(self, pos):
        idx = self.view.indexAt(pos)
        if not idx.isValid():
            return
        if not self.view.selectionModel().isRowSelected(idx.row(), idx.parent()):
            self.view.selectionModel().setCurrentIndex(
                idx, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
        procs = self.selected_procs()
        if not procs:
            return
        menu = actions.build_process_menu(self.ctx, procs, parent=self.view)
        if len(procs) == 1:  # "Go to details" would point at this very page
            for a in menu.actions():
                if a.text() == "Go to details":
                    menu.removeAction(a)
        menu.exec(self.view.viewport().mapToGlobal(pos))

    def shutdown(self):
        save_header(self.view, self.model, "details")
