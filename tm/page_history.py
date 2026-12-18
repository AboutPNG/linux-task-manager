"""App history page: resources each app has used since a date, like the Windows 11 Task Manager
'App history' tab. Data is accumulated on every snapshot (even while the page is hidden) and kept in
~/.local/share/TaskManager/app_history.json (override with the TM_HISTORY_FILE environment variable).
"""
import datetime
import json
import os
import time

import psutil
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QTreeView, QVBoxLayout, QWidget

from . import actions
from ._table_model import (
    Col, KeyedTreeModel, SortFilterProxy, apply_column_defaults, cached_app_icon,
    install_header_menu, restore_header, save_header,
)
from .common import command_button, confirm, fmt_hms, fmt_mem, page_header, setting, setup_tree

SAVE_EVERY_S = 60
SETTING_EVERY_S = 3
VERSION = 1
KERNEL_KEY = "kernel"


def history_path():
    return os.environ.get("TM_HISTORY_FILE") or os.path.join(
        os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"),
        "TaskManager", "app_history.json")


def fmt_mb(n):
    """Windows App history style: '0 MB', '12.3 MB', '1.2 GB'."""
    mb = (n or 0) / 2**20
    if mb < 0.05:
        return "0 MB"
    if mb >= 1024:
        return f"{mb / 1024:.1f} GB"
    return f"{mb:.1f} MB"


class History:
    """Per-app accumulated usage (pure Python; no Qt)."""

    FIELDS = ("cpu", "net", "disk", "gpu", "peak_mem")

    def __init__(self, path=None):
        self.path = path or history_path()
        self.since = time.time()
        self.apps = {}          # key -> {"name", "icon", "cpu" s, "net" B, "disk" B, "gpu" s, "peak_mem" B, "last"}
        self.prev_cpu = {}      # (pid, create_time) -> cpu_time
        self.prev_time = None
        self.changed = False
        self.load()

    # ---- persistence
    def load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                return
            self.since = float(data.get("since") or self.since)
            for k, v in (data.get("apps") or {}).items():
                if isinstance(v, dict):
                    e = {"name": str(v.get("name") or k), "icon": str(v.get("icon") or ""),
                         "last": float(v.get("last") or 0)}
                    for fld in self.FIELDS:
                        e[fld] = float(v.get(fld) or 0)
                    self.apps[k] = e
        except (OSError, ValueError, TypeError):
            pass

    def save(self):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"version": VERSION, "since": self.since, "apps": self.apps}, f, indent=0)
            os.replace(tmp, self.path)
            self.changed = False
            return True
        except OSError:
            return False

    def reset(self):
        self.since = time.time()
        self.apps = {}
        self.changed = True

    # ---- accumulation
    def add_snapshot(self, snap, all_processes=False):
        dt = float(snap.get("interval") or 1.0)
        now = snap.get("time") or time.time()
        if self.prev_time is not None and now <= self.prev_time:
            return  # same snapshot delivered again (page switch): count it once
        ncpu = psutil.cpu_count() or 1
        prev_cpu, new_cpu = self.prev_cpu, {}
        prev_time = self.prev_time
        mem_now = {}
        for p in snap["procs"].values():
            k = (p["pid"], p.get("create_time"))
            ct = p.get("cpu_time") or 0.0
            new_cpu[k] = ct
            if p.get("group") == "app" and p.get("app_key"):
                key, name, ic = "app:" + p["app_key"], p.get("app_name") or p["app_key"], p.get("app_icon") or ""
            elif not all_processes:
                continue
            elif p.get("kernel_thread"):
                key, name, ic = KERNEL_KEY, "Linux kernel (threads)", "cpu"
            else:
                key, name, ic = "proc:" + p["name"], p["name"], ""
            # CPU time: exact delta of the process' CPU seconds. A process that started after the
            # previous snapshot counts fully; on the very first snapshot we only take a baseline.
            prev = prev_cpu.get(k)
            if prev is not None:
                dcpu = max(0.0, ct - prev)
            elif prev_time is not None and (p.get("create_time") or 0) >= prev_time - 1:
                dcpu = ct
            elif prev_time is not None:
                dcpu = (p.get("cpu") or 0) * dt / 100 * ncpu  # fallback: % of the whole machine
            else:
                dcpu = 0.0
            e = self.apps.get(key)
            if e is None:
                e = self.apps[key] = {"name": name, "icon": ic, "last": now,
                                      **{f: 0.0 for f in self.FIELDS}}
            e["name"], e["last"] = name, now
            if ic:
                e["icon"] = ic
            e["cpu"] += dcpu
            e["net"] += (p.get("net_rate") or 0) * dt
            e["disk"] += (p.get("disk_rate") or 0) * dt
            e["gpu"] += (p.get("gpu") or 0) / 100.0 * dt
            mem_now[key] = mem_now.get(key, 0) + (p.get("mem") or 0)
        for key, m in mem_now.items():
            e = self.apps[key]
            if m > e["peak_mem"]:
                e["peak_mem"] = float(m)
        self.prev_cpu = new_cpu
        self.prev_time = now
        if mem_now:
            self.changed = True


# --------------------------------------------------------------------------- page

def _heat(field):
    return lambda r: r["heat"].get(field, 0.0)


COLUMNS = [
    Col("name", "Name", lambda r: r["name"], width=280,
        icon=lambda r: cached_app_icon(r["icon"]),
        tip=lambda r: f"{r['name']}\nLast used: {r['last_text']}" if r["last_text"] else r["name"]),
    Col("cpu", "CPU time", lambda r: fmt_hms(r["cpu"]), sort=lambda r: r["cpu"], width=95, right=True,
        heat=_heat("cpu"), header_tip="Processor time the app has used"),
    Col("net", "Network", lambda r: fmt_mb(r["net"]), sort=lambda r: r["net"], width=95, right=True,
        heat=_heat("net"), header_tip="Data the app sent and received over TCP"),
    Col("disk", "Disk", lambda r: fmt_mb(r["disk"]), sort=lambda r: r["disk"], width=95, right=True,
        heat=_heat("disk"), header_tip="Data the app read from and wrote to disk"),
    Col("gpu", "GPU time", lambda r: fmt_hms(r["gpu"]), sort=lambda r: r["gpu"], width=95, right=True,
        heat=_heat("gpu"), header_tip="Time the graphics card spent working for the app"),
    Col("peak_mem", "Peak memory", lambda r: fmt_mem(r["peak_mem"]), sort=lambda r: r["peak_mem"], width=105,
        right=True, heat=_heat("peak_mem"), header_tip="Most memory the app used at one time"),
    Col("last", "Last used", lambda r: r["last_text"], sort=lambda r: r["last"], width=130, visible=False),
]


class Page(QWidget):
    title = "App history"
    icon_name = "view-history"
    searchable = True

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.history = History()
        self.last_save = time.time()
        self.all_processes = setting("history_all_processes", False, bool)
        self.setting_time = time.time()
        self.dirty = True
        self.filter_text = ""

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 4)
        self.delete_btn = command_button("Delete usage history", "edit-clear-history",
                                         "Forget the usage collected so far and start counting again",
                                         self.delete_history)
        lay.addWidget(page_header(self.title, self.delete_btn))
        self.since_lbl = QLabel()
        self.since_lbl.setContentsMargins(4, 0, 4, 6)
        lay.addWidget(self.since_lbl)

        self.model = KeyedTreeModel(COLUMNS, self)
        self.proxy = SortFilterProxy(self.model, parent=self)
        self.proxy.set_predicate(self._accept)
        self.view = QTreeView()
        setup_tree(self.view)
        self.view.setModel(self.proxy)
        apply_column_defaults(self.view, self.model)
        if not restore_header(self.view, self.model, "history"):
            self.view.sortByColumn(1, Qt.DescendingOrder)
        install_header_menu(self.view, self.model)
        self.view.customContextMenuRequested.connect(self.context_menu)
        lay.addWidget(self.view, 1)
        self.update_since()

    # ---- data
    def on_snapshot(self, snap):
        now = time.time()
        if now - self.setting_time > SETTING_EVERY_S:
            self.setting_time = now
            all_p = setting("history_all_processes", False, bool)
            if all_p != self.all_processes:
                self.all_processes = all_p
                self.proxy.invalidateFilter()
        self.history.add_snapshot(snap, self.all_processes)
        if now - self.last_save > SAVE_EVERY_S:
            self.last_save = now
            if self.history.changed:
                self.history.save()
        win = self.window()
        if not self.isVisible() or (win is not None and win.isMinimized()):
            self.dirty = True
            return
        self.apply()

    def on_shown(self):
        if self.dirty:
            self.apply()

    def apply(self):
        self.dirty = False
        apps = self.history.apps
        shown = [k for k in apps if self.all_processes or k.startswith("app:")]
        maxima = {f: max((apps[k][f] for k in shown), default=0.0) for f in History.FIELDS}
        items = []
        for k, e in apps.items():
            heat = {f: (e[f] / maxima[f]) ** 0.5 if maxima[f] > 0 else 0.0 for f in History.FIELDS}
            last = e.get("last") or 0
            row = dict(e, key=k, heat={f: round(v, 2) for f, v in heat.items()},
                       last_text=datetime.datetime.fromtimestamp(last).strftime("%Y-%m-%d %H:%M") if last else "")
            items.append((k, row, None))
        self.model.set_items(items)
        self.update_since()

    def update_since(self):
        from PySide6.QtCore import QDate, QLocale
        d = datetime.date.fromtimestamp(self.history.since)
        text = QLocale().toString(QDate(d.year, d.month, d.day), QLocale.ShortFormat)
        who = "all accounts" if self.all_processes else "current user account"
        self.since_lbl.setText(f"Resource usage since {text} for {who}.")

    def _accept(self, node):
        if not self.all_processes and not str(node.key).startswith("app:"):
            return False
        t = self.filter_text
        return not t or t in node.row["name"].casefold() or t in str(node.key).casefold()

    def set_filter(self, text):
        text = (text or "").strip().casefold()
        if text != self.filter_text:
            self.filter_text = text
            self.proxy.invalidateFilter()

    # ---- actions
    def delete_history(self):
        if not confirm(self, "Delete usage history",
                       "Delete the app usage history collected so far?",
                       ok_text="Delete usage history",
                       informative="Task Manager will forget how much each app has used and start counting "
                                   "again from now. Your apps and files are not affected."):
            return
        self.history.reset()
        self.history.save()
        self.last_save = time.time()
        self.apply()
        self.ctx.status("Usage history deleted")

    def context_menu(self, pos):
        idx = self.view.indexAt(pos)
        if not idx.isValid() or self.ctx.last is None:
            return
        key = self.proxy.node(idx).key
        procs = []
        for p in self.ctx.last["procs"].values():
            if key.startswith("app:") and p.get("app_key") == key[4:]:
                procs.append(p)
            elif key.startswith("proc:") and p["name"] == key[5:]:
                procs.append(p)
        if not procs:
            return  # the app is not running right now
        actions.build_process_menu(self.ctx, procs, parent=self.view).exec(self.view.viewport().mapToGlobal(pos))

    def shutdown(self):
        save_header(self.view, self.model, "history")
        self.history.save()
