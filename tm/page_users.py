"""Users page: one row per signed-in person with the total resources of their programs,
like the Windows 11 Task Manager 'Users' tab. Expand a user to see their apps and processes."""
import datetime
import json
import os
import pwd
import time

import psutil
from PySide6.QtCore import QItemSelectionModel, Qt
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import QLabel, QMenu, QTreeView, QVBoxLayout, QWidget

from . import actions
from ._table_model import (
    Col, KeyedTreeModel, SortFilterProxy, apply_column_defaults, cached_app_icon,
    install_header_menu, restore_header, save_header,
)
from .common import (
    command_button, confirm, fmt_bits, fmt_mem, fmt_rate, icon, page_header, run, run_task,
    setup_tree,
)

MY_UID = os.getuid()
SESSION_PROPS = ["Id", "Name", "User", "State", "Remote", "RemoteHost", "Timestamp", "Type", "Class",
                 "Seat", "TTY", "Desktop", "Service"]
SESSION_REFRESH_S = 5


# --------------------------------------------------------------------------- sessions (worker thread)

def _parse_time(s):
    """'Sat 2026-12-12 15:12:31 CST' -> epoch (local time) or None."""
    parts = (s or "").split()
    if len(parts) >= 3:
        try:
            return datetime.datetime.strptime(f"{parts[1]} {parts[2]}", "%Y-%m-%d %H:%M:%S").timestamp()
        except ValueError:
            pass
    return None


def collect_sessions():
    """-> {"sessions": [dict], "terminals": [psutil suser]} (runs loginctl; call in the background)."""
    ids = []
    r = run(["loginctl", "list-sessions", "--no-legend", "--json=short"], timeout=5)
    if r.returncode == 0 and r.stdout.strip().startswith("["):
        try:
            ids = [str(s["session"]) for s in json.loads(r.stdout)]
        except (ValueError, KeyError, TypeError):
            ids = []
    if not ids:
        r = run(["loginctl", "list-sessions", "--no-legend"], timeout=5)
        ids = [line.split()[0] for line in r.stdout.splitlines() if line.split()]
    sessions = []
    if ids:
        cmd = ["loginctl", "show-session"] + ids
        for p in SESSION_PROPS:
            cmd += ["-p", p]
        r = run(cmd, timeout=5)
        cur = {}
        for line in r.stdout.splitlines() + [""]:
            if not line.strip():
                if cur:
                    sessions.append(cur)
                cur = {}
                continue
            k, _, v = line.partition("=")
            cur[k] = v
    out = []
    for s in sessions:
        try:
            uid = int(s.get("User", "-1"))
        except ValueError:
            uid = -1
        out.append({
            "id": s.get("Id", ""), "uid": uid, "user": s.get("Name", ""), "state": s.get("State", ""),
            "remote": s.get("Remote") == "yes", "remote_host": s.get("RemoteHost", ""),
            "since": _parse_time(s.get("Timestamp")), "type": s.get("Type", ""),
            "class": s.get("Class", ""), "seat": s.get("Seat", ""), "tty": s.get("TTY", ""),
            "desktop": s.get("Desktop", ""), "service": s.get("Service", ""),
        })
    try:
        terms = [{"name": u.name, "terminal": u.terminal or "", "host": u.host or "", "started": u.started}
                 for u in psutil.users()]
    except Exception:  # noqa: BLE001
        terms = []
    return {"sessions": out, "terminals": terms}


def real_sessions(sessions):
    """Sessions a person signed in to (not the per-user service manager)."""
    return [s for s in sessions if s["class"].startswith("user")]


# --------------------------------------------------------------------------- formatting / columns

def _fmt_time(t):
    return datetime.datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M") if t else ""


_FULLNAME = {}


def full_name(username):
    v = _FULLNAME.get(username)
    if v is None:
        try:
            v = pwd.getpwnam(username).pw_gecos.split(",")[0].strip()
        except (KeyError, OSError):
            v = ""
        _FULLNAME[username] = v
    return v


_AVATAR = {}


def user_icon(username):
    ic = _AVATAR.get(username)
    if ic is None:
        paths = [f"/var/lib/AccountsService/icons/{username}"]
        try:
            paths.append(os.path.join(pwd.getpwnam(username).pw_dir, ".face.icon"))
        except KeyError:
            pass
        ic = None
        for p in paths:
            try:
                if os.path.isfile(p) and os.access(p, os.R_OK):
                    ic = QIcon(p)
                    break
            except OSError:
                pass
        if ic is None or ic.isNull():
            ic = icon("user-identity", "system-users")
        _AVATAR[username] = ic
    return ic


def _icon(r):
    k = r["kind"]
    if k == "user":
        return user_icon(r["user"])
    if k == "system":
        return icon("preferences-system", "system-users")
    if k == "account":
        return icon("cpu", "preferences-system") if r.get("kernel") else icon("user-identity", "system-users")
    return cached_app_icon(r.get("icon") or "")


def _name(r):
    if r["kind"] in ("user", "system", "account", "app"):
        return f"{r['name']} ({r['count']})"
    return r["name"]


def _status(r):
    return r.get("status", "")


def _session_tip(r):
    lines = []
    if r["kind"] == "user":
        fn = full_name(r["user"])
        lines.append(f"{fn} ({r['user']})" if fn and fn != r["user"] else r["user"])
        lines.append(f"User ID: {r['uid']}")
        for s in r.get("sessions", []):
            where = ", ".join(x for x in (s["seat"], s["tty"], s["type"].capitalize() if s["type"] else "",
                                          s["desktop"]) if x)
            remote = f", from {s['remote_host']}" if s["remote"] and s["remote_host"] else ""
            lines.append(f"Session {s['id']}: {s['state']} ({where}{remote}), "
                         f"signed in {_fmt_time(s['since']) or '?'}")
        for t in r.get("terminals", []):
            host = f" from {t['host']}" if t["host"] else ""
            lines.append(f"Terminal {t['terminal']}{host}, since {_fmt_time(t['started'])}")
        if not r.get("sessions"):
            lines.append("No sign-in session: these programs keep running in the background.")
        lines.append(f"{r['count']} processes")
    elif r["kind"] == "system":
        lines.append("Accounts used by Linux itself and by system services (root, systemd-…, …).")
    elif r["kind"] == "account":
        lines.append("Threads that are part of the Linux kernel" if r.get("kernel") else
                     f"System account {r['name']}")
    elif r["kind"] == "app":
        lines.append(f"{r['name']}: {r['count']} processes")
    else:
        p = r["proc"]
        lines.append(f"{p['name']} (PID {p['pid']})")
        if p.get("cmdline"):
            lines.append(" ".join(p["cmdline"])[:300])
    return "\n".join(lines)


def _heat(key, scale):
    return lambda r: min(1.0, (r.get(key) or 0) / scale)


MEM_TOTAL = psutil.virtual_memory().total


def _sessions_text(r, fn):
    return ", ".join(x for x in (fn(s) for s in r.get("sessions", [])) if x)


COLUMNS = [
    Col("name", "User", _name, sort=lambda r: r["name"].casefold(), width=280, icon=_icon,
        tip=_session_tip, bold=lambda r: r["kind"] in ("user", "system")),
    Col("status", "Status", _status, width=110),
    Col("cpu", "CPU", lambda r: f"{r['cpu']:.1f}%", sort=lambda r: float(r["cpu"]), width=75, right=True,
        heat=_heat("cpu", 100.0), header_tip="Share of all processor time"),
    Col("mem", "Memory", lambda r: fmt_mem(r["mem"]), sort=lambda r: float(r["mem"]), width=95, right=True,
        heat=lambda r: min(1.0, 4 * r["mem"] / MEM_TOTAL), header_tip="Private memory in use"),
    Col("disk", "Disk", lambda r: fmt_rate(r["disk"]), sort=lambda r: float(r["disk"]), width=80, right=True,
        heat=_heat("disk", 50 * 2**20)),
    Col("net", "Network", lambda r: fmt_bits(r["net"]), sort=lambda r: float(r["net"]), width=85, right=True,
        heat=_heat("net", 12.5e6), header_tip="TCP traffic (only visible for your own processes)"),
    Col("gpu", "GPU", lambda r: f"{r['gpu']:.0f}%", sort=lambda r: float(r["gpu"]), width=60, right=True,
        heat=_heat("gpu", 100.0)),
    Col("since", "Signed in", lambda r: _fmt_time(r.get("since")), sort=lambda r: float(r.get("since") or 0),
        width=130, header_tip="When the user signed in"),
    Col("session_id", "ID", lambda r: _sessions_text(r, lambda s: s["id"]), width=50, visible=False,
        header_tip="loginctl session ID"),
    Col("session", "Session", lambda r: _sessions_text(
        r, lambda s: " ".join(x for x in (s["type"].capitalize() if s["type"] != "unspecified" else "",
                                          s["tty"] or s["seat"]) if x)),
        width=120, visible=False, header_tip="Session type and terminal"),
    Col("client", "Client name", lambda r: _sessions_text(r, lambda s: s["remote_host"]), width=110,
        visible=False, header_tip="Remote computer (for SSH or remote desktop sessions)"),
    Col("pid", "PID", lambda r: str(r["proc"]["pid"]) if r["kind"] == "proc" else "",
        sort=lambda r: float(r["proc"]["pid"]) if r["kind"] == "proc" else 0.0, width=70, right=True,
        visible=False),
]


def _sum(procs):
    return {"cpu": sum(p.get("cpu") or 0 for p in procs), "mem": sum(p.get("mem") or 0 for p in procs),
            "disk": sum(p.get("disk_rate") or 0 for p in procs),
            "net": sum(p.get("net_rate") or 0 for p in procs),
            "gpu": min(100.0, sum(p.get("gpu") or 0 for p in procs)), "count": len(procs)}


def _proc_row(p):
    return dict(kind="proc", name=p["name"], icon=p.get("app_icon") or "", proc=p, cpu=p.get("cpu") or 0,
                mem=p.get("mem") or 0, disk=p.get("disk_rate") or 0, net=p.get("net_rate") or 0,
                gpu=p.get("gpu") or 0, status="Suspended" if p.get("status") == "stopped" else "")


def _proc_items(procs, group_apps=True):
    """Children of a user/account row: app groups (with their processes) and single processes."""
    items, apps = [], {}
    for p in procs:
        if group_apps and p.get("app_key"):
            apps.setdefault(p["app_key"], []).append(p)
        else:
            items.append((p["pid"], _proc_row(p), None))
    for key, ps in apps.items():
        row = dict(kind="app", name=ps[0].get("app_name") or key, icon=ps[0].get("app_icon") or "",
                   app_key=key, pids=[p["pid"] for p in ps], status="", **_sum(ps))
        if all(p.get("status") == "stopped" for p in ps):
            row["status"] = "Suspended"
        items.append(("app:" + key, row, [(p["pid"], _proc_row(p), None) for p in ps]))
    return items


def is_human(uid, username=""):
    return 1000 <= uid < 60000 and username not in ("nobody",)


# --------------------------------------------------------------------------- page

class Page(QWidget):
    title = "Users"
    icon_name = "system-users"
    searchable = True

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.snap = None
        self.dirty = False
        self.filter_text = ""
        self.sessions = {"sessions": [], "terminals": []}
        self.sessions_time = 0.0
        self.sessions_busy = False
        self.expanded_me = False
        self.pending_pid = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 4)
        self.end_btn = command_button("End task", "process-stop", "Ask the selected program to close (Del)",
                                      self.end_selected)
        self.signout_btn = command_button("Sign out", "system-log-out", "Sign out the selected user",
                                          self.sign_out)
        lay.addWidget(page_header(self.title, self.end_btn, self.signout_btn))

        self.model = KeyedTreeModel(COLUMNS, self)
        self.proxy = SortFilterProxy(self.model, recursive=True, parent=self)
        self.view = QTreeView()
        setup_tree(self.view, root_decorated=True)
        self.view.setModel(self.proxy)
        apply_column_defaults(self.view, self.model)
        if not restore_header(self.view, self.model, "users"):
            self.view.sortByColumn(0, Qt.AscendingOrder)
        install_header_menu(self.view, self.model)
        self.view.customContextMenuRequested.connect(self.context_menu)
        self.view.selectionModel().selectionChanged.connect(self.update_buttons)
        lay.addWidget(self.view, 1)

        for seq, mode in ((QKeySequence(Qt.Key_Delete), "end"),
                          (QKeySequence(Qt.SHIFT | Qt.Key_Delete), "kill")):
            sc = QShortcut(seq, self.view, lambda m=mode: self.end_selected(m))
            sc.setContext(Qt.WidgetWithChildrenShortcut)

        self.note = QLabel()
        self.note.setEnabled(False)
        self.note.setWordWrap(True)
        lay.addWidget(self.note)
        self.update_buttons()
        self.refresh_sessions()

    # ---- sessions
    def refresh_sessions(self):
        if self.sessions_busy:
            return
        self.sessions_busy = True
        self.sessions_time = time.time()

        def done(res):
            self.sessions_busy = False
            self.sessions = res
            if self.snap is not None and self.isVisible():
                self.apply()

        def failed(_msg):
            self.sessions_busy = False
        run_task(collect_sessions, done=done, failed=failed)

    # ---- data
    def on_snapshot(self, snap):
        self.snap = snap
        win = self.window()
        if not self.isVisible() or (win is not None and win.isMinimized()):
            self.dirty = True
            return
        if time.time() - self.sessions_time > SESSION_REFRESH_S:
            self.refresh_sessions()
        self.apply()

    def on_shown(self):
        if time.time() - self.sessions_time > SESSION_REFRESH_S:
            self.refresh_sessions()
        if self.dirty and self.snap is not None:
            self.apply()

    def build_items(self, snap):
        procs = snap["procs"].values()
        sessions = real_sessions(self.sessions["sessions"])
        by_uid, names = {}, {}
        for p in procs:
            uid = p.get("uid", -1)
            by_uid.setdefault(uid, []).append(p)
            names.setdefault(uid, p.get("username") or str(uid))
        for s in sessions:
            names.setdefault(s["uid"], s["user"])
            by_uid.setdefault(s["uid"], [])
        items, system_items, system_procs = [], [], []
        for uid, ps in by_uid.items():
            name = names.get(uid, str(uid))
            sess = [s for s in sessions if s["uid"] == uid]
            if is_human(uid, name) or sess:
                terms = [t for t in self.sessions["terminals"] if t["name"] == name]
                states = {s["state"] for s in sess}
                status = ("Active" if "active" in states else "Signed in" if "online" in states
                          else "Disconnected" if sess else "Not signed in")
                since = min((s["since"] for s in sess if s["since"]), default=None)
                row = dict(kind="user", name=full_name(name) or name, user=name, uid=uid, status=status,
                           sessions=sess, terminals=terms, since=since, is_me=uid == MY_UID, **_sum(ps))
                items.append((("user", uid), row, _proc_items(ps)))
            else:
                kern = [p for p in ps if p.get("kernel_thread")]
                rest = [p for p in ps if not p.get("kernel_thread")]
                if rest:
                    row = dict(kind="account", name=name, uid=uid, status="", **_sum(rest))
                    system_items.append((("acct", uid), row, _proc_items(rest, group_apps=False)))
                if kern:
                    row = dict(kind="account", name="Linux kernel", uid=uid, kernel=True, status="", **_sum(kern))
                    system_items.append((("kernel",), row, _proc_items(kern, group_apps=False)))
                system_procs.extend(ps)
        if system_items:
            row = dict(kind="system", name="System accounts", status="", **_sum(system_procs))
            items.append((("system",), row, system_items))
        return items

    def apply(self):
        self.dirty = False
        snap = self.snap
        self.model.set_items(self.build_items(snap))
        # Windows-style headers with totals: "12%" over "CPU"
        disks = snap.get("disks") or []
        nets = snap.get("nets") or []
        gpus = snap.get("gpus") or []
        speed = sum((n.get("speed_mbps") or 0) * 1e6 / 8 for n in nets if n.get("up"))
        net_pct = 100 * sum(n["sent_rate"] + n["recv_rate"] for n in nets) / speed if speed else 0
        self.model.set_header_text("cpu", f"{snap['cpu']['total']:.0f}%\nCPU")
        self.model.set_header_text("mem", f"{snap['mem']['percent']:.0f}%\nMemory")
        self.model.set_header_text("disk", f"{max((d['active'] for d in disks), default=0):.0f}%\nDisk")
        self.model.set_header_text("net", f"{min(100, net_pct):.0f}%\nNetwork")
        self.model.set_header_text("gpu", f"{max((g['util'] for g in gpus), default=0):.0f}%\nGPU")
        if not self.expanded_me:
            idx = self.proxy.mapFromSource(self.model.index_for_path(("user", MY_UID)))
            if idx.isValid():
                self.view.expand(idx)
                self.expanded_me = True
        if self.pending_pid is not None:
            pid, self.pending_pid = self.pending_pid, None
            self.select_pid(pid, retry=False)
        others = [s for s in real_sessions(self.sessions["sessions"]) if s["uid"] != MY_UID]
        self.note.setText("Other people are signed in to this computer." if others else
                          "Only you are signed in. Programs of system accounts run in the background "
                          "for Linux and its services.")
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
            r = node.row
            if r["kind"] == "proc":
                p = r["proc"]
                if text.isdigit() and str(p["pid"]).startswith(text):
                    return True
                return (text in p["name"].casefold() or text in (p.get("username") or "").casefold()
                        or text in (p.get("app_name") or "").casefold()
                        or text in " ".join(p.get("cmdline") or ()).casefold())
            return text in r["name"].casefold() or text in (r.get("user") or "").casefold()
        self.proxy.set_predicate(match)
        if text:
            self.view.expandAll()

    def _find_pid(self, pid):
        for node in self.model.iter_nodes():
            if node.key == pid and node.row["kind"] == "proc":
                return node
        return None

    def select_pid(self, pid, retry=True):
        if self.dirty and self.snap is not None:
            self.apply()
        node = self._find_pid(pid)
        if node is None:
            if retry:
                self.pending_pid = pid
                self.ctx.refresh()
            return
        src = self.model.createIndex(node.pos, 0, node)
        idx = self.proxy.mapFromSource(src)
        if not idx.isValid():
            return
        p = idx.parent()
        while p.isValid():
            self.view.expand(p)
            p = p.parent()
        self.view.selectionModel().setCurrentIndex(
            idx, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
        self.view.scrollTo(idx, QTreeView.PositionAtCenter)

    # ---- selection
    def selected_rows(self):
        rows = []
        for i in self.view.selectionModel().selectedRows(0):
            r = self.proxy.node(i).row
            if r is not None:
                rows.append(r)
        return rows

    def selected_procs(self):
        procs, live = [], (self.snap or {}).get("procs", {})
        for r in self.selected_rows():
            if r["kind"] == "proc":
                procs.append(live.get(r["proc"]["pid"], r["proc"]))
            elif r["kind"] == "app":
                procs.extend(live[pid] for pid in r["pids"] if pid in live)
        return list({p["pid"]: p for p in procs}.values())

    def selected_user(self):
        """The user row of the (first) selected item, or None."""
        idxs = self.view.selectionModel().selectedRows(0)
        if not idxs:
            return None
        idx = idxs[0]
        while idx.parent().isValid():
            idx = idx.parent()
        r = self.proxy.node(idx).row
        return r if r and r["kind"] == "user" else None

    def update_buttons(self, *_):
        self.end_btn.setEnabled(bool(self.selected_procs()))
        u = self.selected_user()
        if u is None:
            self.signout_btn.setEnabled(False)
            self.signout_btn.setToolTip("Select a user to sign out")
        elif u["is_me"]:
            self.signout_btn.setEnabled(False)
            self.signout_btn.setToolTip("Use your desktop environment menu to sign out")
        elif not u["sessions"]:
            self.signout_btn.setEnabled(False)
            self.signout_btn.setToolTip(f"{u['user']} is not signed in (only background programs run)")
        else:
            self.signout_btn.setEnabled(True)
            self.signout_btn.setToolTip(f"Sign out {u['user']} (closes all of their programs)")

    # ---- actions
    def end_selected(self, mode="end"):
        procs = self.selected_procs()
        if procs:
            actions.end_processes(self.ctx, procs, mode, self)

    def sign_out(self):
        u = self.selected_user()
        if u is None or u["is_me"] or not u["sessions"]:
            return
        ids = [s["id"] for s in u["sessions"]]
        if not confirm(self, "Sign out user",
                       f"Are you sure you want to sign out {u['user']}?",
                       ok_text="Sign out user",
                       informative=f"All of {u['user']}'s open programs will be closed right away. "
                                   "Any unsaved work they have will be lost. You will be asked for your "
                                   "password."):
            return
        self.ctx.status(f"Signing out {u['user']}…", 3000)

        def work():
            results = [run(["pkexec", "loginctl", "terminate-session", sid], timeout=120) for sid in ids]
            return [r for r in results if r.returncode != 0]

        def done(failed):
            if failed:
                msg = (failed[0].stderr or failed[0].stdout).strip() or "not authorized"
                self.ctx.status(f"Could not sign out {u['user']}: {msg}")
            else:
                self.ctx.status(f"{u['user']} was signed out")
            self.sessions_time = 0
            self.ctx.refresh()
        run_task(work, done=done, failed=lambda m: self.ctx.status(f"Sign out failed: {m}"))

    def context_menu(self, pos):
        idx = self.view.indexAt(pos)
        if not idx.isValid():
            return
        if not self.view.selectionModel().isRowSelected(idx.row(), idx.parent()):
            self.view.selectionModel().setCurrentIndex(
                idx, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
        row = self.proxy.node(idx).row
        if row is None:
            return
        gpos = self.view.viewport().mapToGlobal(pos)
        expand = ("Collapse" if self.view.isExpanded(idx) else "Expand", "view-list-tree",
                  lambda: self.view.setExpanded(idx, not self.view.isExpanded(idx)))
        if row["kind"] in ("proc", "app"):
            procs = self.selected_procs()
            extra = [expand] if row["kind"] == "app" else None
            actions.build_process_menu(self.ctx, procs, parent=self.view, extra=extra).exec(gpos)
            return
        m = QMenu(self.view)
        m.addAction(icon(expand[1]), expand[0], expand[2])
        if row["kind"] == "user":
            m.addSeparator()
            a = m.addAction(icon("system-log-out"), "Sign out", self.sign_out)
            a.setEnabled(self.signout_btn.isEnabled())
            if row["is_me"]:
                a.setText("Sign out (use the Plasma menu)")
        m.exec(gpos)

    def shutdown(self):
        save_header(self.view, self.model, "users")

