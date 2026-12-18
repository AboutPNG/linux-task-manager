"""Process actions shared by the Processes, Details and Users pages.

Non-GUI functions (safe to call from tests / worker threads):
    process_warnings(proc)            -> list of warning strings (critical, other user, service, self)
    descendants(pid)                  -> [pid, ...] children recursively
    send_signal(pids, sig)            -> {"ok": [...], "gone": [...], "failed": [(pid, msg)], "elevated": bool}
    set_priority(pids, nice)          -> same shape as send_signal
    priority_name(nice)               -> 'Normal', 'Below normal', ...
    open_file_location(path)          -> opens the file manager with the file selected

GUI helpers:
    end_processes(ctx, procs, mode, parent=None)   mode: 'end' (SIGTERM) | 'tree' | 'kill' (SIGKILL)
                                                   | 'suspend' (SIGSTOP) | 'resume' (SIGCONT)
        asks for confirmation when needed, then runs in the background and reports in the status bar.
    change_priority(ctx, procs, nice, parent=None)
    build_process_menu(ctx, procs, parent=None, extra=None) -> QMenu (Windows-style right-click menu)
    PropertiesDialog(proc_dict, parent)
"""
import datetime
import os
import shutil
import signal
import subprocess
import time
import urllib.parse

import psutil
from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFormLayout, QLabel, QMenu, QMessageBox, QPlainTextEdit, QTabWidget,
    QVBoxLayout, QWidget,
)

from . import APP_NAME
from .common import fmt_bytes, fmt_hms, icon, run, run_task

MY_UID = os.getuid()
MY_PID = os.getpid()

# Processes whose loss would break the desktop session or the system.
CRITICAL_NAMES = {
    "systemd", "init", "kwin_wayland", "kwin_x11", "kwin_wayland_wrapper", "plasmashell", "Xwayland",
    "Xorg", "gnome-shell", "mutter", "cinnamon", "xfwm4", "xfdesktop", "marco", "mate-panel",
    "sway", "hyprland", "Hyprland", "wayfire", "i3", "openbox", "lxqt-panel",
    "sddm", "sddm-helper", "gdm", "gdm3", "lightdm", "greetd", "ly",
    "dbus-daemon", "dbus-broker", "dbus-broker-launch",
    "pipewire", "wireplumber", "pipewire-pulse", "pulseaudio",
    "ksmserver", "kded6", "kded5", "startplasma-wayland", "plasma_session",
    "systemd-logind", "systemd-journald", "systemd-udevd", "NetworkManager",
    "polkitd", "login", "agetty", "kwalletd6", "gnome-keyring-daemon",
    "xdg-desktop-portal", "xdg-desktop-portal-kde", "xdg-desktop-portal-gtk",
    "xdg-desktop-portal-gnome", "xdg-desktop-portal-hyprland", "xdg-desktop-portal-wlr",
    "systemd-userdbd", "systemd-resolved", "systemd-timesyncd", "udisksd", "upowerd",
}
# Optional user services to warn about before stopping their processes directly.
# Example: {"my-service.service": "my background daemon"}
PROTECTED_SERVICES = {}

# Windows priority classes mapped to Linux nice values.
PRIORITIES = [
    ("Realtime", -20), ("High", -10), ("Above normal", -5), ("Normal", 0), ("Below normal", 5),
    ("Low", 19),
]

SIG_NAMES = {signal.SIGTERM: "TERM", signal.SIGKILL: "KILL", signal.SIGSTOP: "STOP",
             signal.SIGCONT: "CONT", signal.SIGINT: "INT", signal.SIGHUP: "HUP"}


def priority_name(nice):
    if nice is None:
        return ""
    if nice <= -15:
        return "Realtime"
    if nice <= -8:
        return "High"
    if nice < 0:
        return "Above normal"
    if nice == 0:
        return "Normal"
    if nice < 10:
        return "Below normal"
    return "Low"


# --------------------------------------------------------------------------- inspection

def proc_dict(pid):
    """Minimal PROC-like dict for a pid (when no snapshot entry is at hand)."""
    try:
        p = psutil.Process(pid)
        with p.oneshot():
            d = {"pid": pid, "name": p.name(), "uid": p.uids().real, "username": p.username(),
                 "ppid": p.ppid(), "nice": p.nice(), "exe": "", "cmdline": [], "service": None,
                 "kernel_thread": pid == 2 or p.ppid() == 2, "is_self": pid == MY_PID}
        try:
            d["exe"] = p.exe()
        except psutil.Error:
            pass
        try:
            d["cmdline"] = p.cmdline()
        except psutil.Error:
            pass
        return d
    except psutil.Error:
        return None


def process_warnings(proc):
    """Reasons to think twice before ending this process (empty list = harmless)."""
    w = []
    name = proc.get("name", "")
    if proc.get("pid") in (1, 2) or proc.get("kernel_thread"):
        w.append("This is a core part of the Linux system. Ending it can crash or freeze the computer.")
    elif name in CRITICAL_NAMES:
        w.append(f"{name} is a critical system or desktop process. Ending it can log you out, "
                 "freeze the screen or make the computer unstable.")
    if proc.get("is_self") or proc.get("pid") == MY_PID:
        w.append("This is Task Manager itself.")
    uid = proc.get("uid")
    if uid is not None and uid != MY_UID and not proc.get("kernel_thread"):
        w.append(f"It belongs to another user ({proc.get('username') or uid}). "
                 "You will be asked for your password.")
    svc = proc.get("service")
    if svc in PROTECTED_SERVICES:
        w.append(f"It is part of {PROTECTED_SERVICES[svc]} ({svc}). systemd may restart it; "
                 "use the Services page to stop the service instead.")
    elif svc and uid is not None and uid != MY_UID:
        w.append(f"It runs as the system service {svc}.")
    return w


def descendants(pid):
    try:
        return [c.pid for c in psutil.Process(pid).children(recursive=True)]
    except psutil.Error:
        return []


# --------------------------------------------------------------------------- non-GUI actions

def _elevated(cmd):
    """Run a command through pkexec (system polkit password prompt). Returns CompletedProcess."""
    if os.geteuid() == 0:
        return run(cmd, timeout=120)
    if not shutil.which("pkexec"):
        return subprocess.CompletedProcess(cmd, 1, "", "pkexec is not installed")
    return run(["pkexec"] + cmd, timeout=300)


def send_signal(pids, sig):
    """Send sig to pids. Processes of other users are signalled together via one pkexec prompt."""
    res = {"ok": [], "gone": [], "failed": [], "elevated": False}
    need_root = []
    for pid in dict.fromkeys(int(p) for p in pids):
        if pid in (0, 1, 2) or pid == MY_PID:
            res["failed"].append((pid, "refused: protected process"))
            continue
        try:
            os.kill(pid, sig)
            res["ok"].append(pid)
        except ProcessLookupError:
            res["gone"].append(pid)
        except PermissionError:
            need_root.append(pid)
        except OSError as e:
            res["failed"].append((pid, str(e)))
    if need_root:
        res["elevated"] = True
        name = SIG_NAMES.get(sig, str(int(sig)))
        r = _elevated(["kill", "-s", name] + [str(p) for p in need_root])
        if r.returncode == 0:
            res["ok"].extend(need_root)
        else:
            msg = (r.stderr or r.stdout).strip() or "not allowed (password dialog cancelled?)"
            if r.returncode in (126, 127):
                msg = "password dialog was cancelled or not authorized"
            for pid in need_root:
                if psutil.pid_exists(pid):
                    res["failed"].append((pid, msg))
                else:
                    res["ok"].append(pid)
    return res


def wait_gone(pids, timeout=3.0):
    """Wait until pids have exited (zombies count as gone). Returns the ones still alive."""
    deadline = time.time() + timeout
    alive = list(pids)
    while alive and time.time() < deadline:
        nxt = []
        for pid in alive:
            try:
                if psutil.Process(pid).status() != psutil.STATUS_ZOMBIE:
                    nxt.append(pid)
            except psutil.Error:
                pass
        alive = nxt
        if alive:
            time.sleep(0.1)
    return alive


def set_priority(pids, nice):
    """Set the nice value. Raising priority (lower nice) or other users' processes needs pkexec."""
    res = {"ok": [], "gone": [], "failed": [], "elevated": False}
    need_root = []
    for pid in dict.fromkeys(int(p) for p in pids):
        try:
            os.setpriority(os.PRIO_PROCESS, pid, nice)
            res["ok"].append(pid)
        except ProcessLookupError:
            res["gone"].append(pid)
        except PermissionError:
            need_root.append(pid)
        except OSError as e:
            res["failed"].append((pid, str(e)))
    if need_root:
        res["elevated"] = True
        r = _elevated(["renice", "-n", str(nice), "-p"] + [str(p) for p in need_root])
        if r.returncode == 0:
            res["ok"].extend(need_root)
        else:
            msg = (r.stderr or r.stdout).strip() or "not allowed"
            res["failed"].extend((p, msg) for p in need_root)
    return res


def open_file_location(path):
    """Show the file in the file manager (Dolphin selects it), or open its folder (non-blocking)."""
    if not path or not os.path.exists(path):
        return False
    uri = QUrl.fromLocalFile(path).toString()
    folder_url = QUrl.fromLocalFile(os.path.dirname(path))
    if shutil.which("gdbus"):
        escaped = uri.replace("\\", "\\\\").replace("'", "\\'")

        def work():
            r = run(["gdbus", "call", "--session", "--dest", "org.freedesktop.FileManager1",
                     "--object-path", "/org/freedesktop/FileManager1",
                     "--method", "org.freedesktop.FileManager1.ShowItems", f"['{escaped}']", ""], timeout=5)
            return r.returncode == 0

        def done(ok):
            if not ok:
                QDesktopServices.openUrl(folder_url)

        run_task(work, done=done, failed=lambda _e: QDesktopServices.openUrl(folder_url))
        return True
    return QDesktopServices.openUrl(folder_url)


def search_online(name):
    q = urllib.parse.quote_plus(f"linux process {name}")
    QDesktopServices.openUrl(QUrl(f"https://duckduckgo.com/?q={q}"))


# --------------------------------------------------------------------------- GUI actions

ACTION_TEXT = {
    "end": ("End task", signal.SIGTERM, "asked to close"),
    "tree": ("End process tree", signal.SIGTERM, "asked to close"),
    "kill": ("Kill", signal.SIGKILL, "killed"),
    "suspend": ("Suspend", signal.SIGSTOP, "suspended"),
    "resume": ("Resume", signal.SIGCONT, "resumed"),
}


def _summarize(res, verb):
    parts = []
    n = len(res["ok"]) + len(res["gone"])
    if n:
        parts.append(f"{n} process{'es' if n != 1 else ''} {verb}")
    if res["failed"]:
        pid, msg = res["failed"][0]
        more = f" (+{len(res['failed']) - 1} more)" if len(res["failed"]) > 1 else ""
        parts.append(f"could not {verb.split()[-1].rstrip('d')} PID {pid}: {msg}{more}")
    return "; ".join(parts) or "Nothing to do"


def end_processes(ctx, procs, mode="end", parent=None, confirm=True):
    """Confirm (when needed) and signal processes in the background.

    procs: list of PROC dicts (from the snapshot) - one entry per process to act on.
    Confirmation is always asked for 'tree' and 'kill', and for 'end'/'suspend' when any process
    is critical, belongs to another user, is Task Manager itself, or is part of a protected service.
    Returns True if the action was started.
    """
    procs = [p for p in procs if p]
    if not procs:
        return False
    label, sig, verb = ACTION_TEXT[mode]
    parent = parent or (ctx.window if ctx else None)
    pids = [p["pid"] for p in procs]
    if mode == "tree":
        for p in procs:
            pids.extend(descendants(p["pid"]))
        pids = list(dict.fromkeys(pids))
    warnings = []
    for p in procs:
        for w in process_warnings(p):
            if w not in warnings:
                warnings.append(w)
    if any(p.get("pid") in (1, 2) or p.get("kernel_thread") or p.get("is_self") for p in procs) \
            and mode in ("end", "tree", "kill", "suspend"):
        QMessageBox.warning(parent, APP_NAME, "Task Manager will not end this process: it is a core "
                            "part of Linux (or Task Manager itself).\n\n" + "\n".join(warnings))
        return False
    ask = mode in ("tree", "kill") or (warnings and mode != "resume")
    if confirm and ask:
        if len(procs) == 1:
            title = f"Do you want to {label.lower()} \"{procs[0]['name']}\" (PID {procs[0]['pid']})?"
        else:
            title = f"Do you want to {label.lower()} these {len(procs)} processes?"
        info = {
            "end": "The program is asked to close. Unsaved data may be lost.",
            "tree": f"This ends the process and everything it started ({len(pids)} processes in total). "
                    "Unsaved data will be lost.",
            "kill": "The process is stopped immediately without a chance to save. Unsaved data will be lost.",
            "suspend": "The process is frozen until you choose Resume.",
        }[mode]
        if warnings:
            info += "\n\n" + "\n".join("• " + w for w in warnings)
        box = QMessageBox(QMessageBox.Warning if warnings else QMessageBox.Question, APP_NAME, title,
                          QMessageBox.Ok | QMessageBox.Cancel, parent)
        box.setInformativeText(info)
        box.button(QMessageBox.Ok).setText(label)
        box.setDefaultButton(QMessageBox.Cancel)
        if box.exec() != QMessageBox.Ok:
            return False

    def work():
        res = send_signal(pids, sig)
        if mode in ("end", "tree", "kill"):
            wait_gone(res["ok"], 1.5)
        return res

    def done(res):
        if ctx:
            ctx.status(f"{label}: " + _summarize(res, verb))
            ctx.refresh()

    if ctx:
        ctx.status(f"{label}…", 3000)
    run_task(work, done=done, failed=lambda m: ctx and ctx.status(f"{label} failed: {m}"))
    return True


def change_priority(ctx, procs, nice, parent=None):
    procs = [p for p in procs if p]
    if not procs:
        return False
    parent = parent or (ctx.window if ctx else None)
    names = ", ".join(sorted({p["name"] for p in procs}))[:80]
    if any(p.get("uid") != MY_UID for p in procs) or any(nice < (p.get("nice") or 0) for p in procs):
        box = QMessageBox(QMessageBox.Question, APP_NAME,
                          f"Change the priority of {names} to {priority_name(nice)} (nice {nice})?",
                          QMessageBox.Ok | QMessageBox.Cancel, parent)
        box.setInformativeText("Raising priority, or changing another user's process, needs your "
                               "password. Changing priority can make the system less responsive.")
        box.button(QMessageBox.Ok).setText("Change priority")
        if box.exec() != QMessageBox.Ok:
            return False
    pids = [p["pid"] for p in procs]

    def done(res):
        if ctx:
            ctx.status("Priority: " + _summarize(res, f"set to {priority_name(nice)}"))
            ctx.refresh()
    run_task(set_priority, pids, nice, done=done)
    return True


def build_process_menu(ctx, procs, parent=None, extra=None):
    """Windows-style right-click menu for one or more PROC dicts.

    extra: optional list of (text, icon_name, callable) added at the top (e.g. 'Switch to', 'Expand').
    """
    procs = [p for p in procs if p]
    m = QMenu(parent)
    if not procs:
        return m
    one = procs[0] if len(procs) == 1 else None
    if extra:
        for text, ic, fn in extra:
            m.addAction(icon(ic), text, fn)
        m.addSeparator()
    m.addAction(icon("process-stop", "dialog-cancel"), "End task",
                lambda: end_processes(ctx, procs, "end", parent))
    m.addAction(icon("edit-delete-remove", "process-stop"), "End process tree",
                lambda: end_processes(ctx, procs, "tree", parent))
    m.addAction(icon("application-exit", "process-stop"), "Kill (force stop)",
                lambda: end_processes(ctx, procs, "kill", parent))
    m.addSeparator()
    stopped = all(p.get("status") == "stopped" for p in procs)
    if stopped:
        m.addAction(icon("media-playback-start"), "Resume", lambda: end_processes(ctx, procs, "resume", parent))
    else:
        m.addAction(icon("media-playback-pause"), "Suspend", lambda: end_processes(ctx, procs, "suspend", parent))
    pm = m.addMenu(icon("view-sort-descending", "speedometer"), "Set priority")
    cur = one.get("nice") if one else None
    for text, nice in PRIORITIES:
        a = pm.addAction(f"{text}  (nice {nice:+d})" if nice else f"{text}  (nice 0)")
        a.setCheckable(True)
        a.setChecked(cur is not None and priority_name(cur) == text)
        a.triggered.connect(lambda _=False, n=nice: change_priority(ctx, procs, n, parent))
    eff = m.addAction(icon("battery-profile-powersave", "speedometer"), "Efficiency mode")
    eff.setToolTip("Lowest priority, so the process uses the CPU only when nothing else needs it")
    eff.setCheckable(True)
    eff.setChecked(bool(one and (one.get("nice") or 0) >= 19))
    eff.triggered.connect(lambda checked: change_priority(ctx, procs, 19 if checked else 0, parent))
    m.addSeparator()
    if one:
        a = m.addAction(icon("document-open-folder", "folder-open"), "Open file location",
                        lambda: open_file_location(one.get("exe")))
        a.setEnabled(bool(one.get("exe")))
        m.addAction(icon("internet-web-browser", "edit-find"), "Search online", lambda: search_online(one["name"]))
        if ctx:
            m.addAction(icon("view-list-details"), "Go to details", lambda: ctx.goto("details", pid=one["pid"]))
            if one.get("service"):
                m.addAction(icon("preferences-system-services", "system-run"), "Go to service",
                            lambda: ctx.goto("services", unit=one["service"]))
    cm = m.addMenu(icon("edit-copy"), "Copy")
    cm.addAction("Name", lambda: QGuiApplication.clipboard().setText("\n".join(p["name"] for p in procs)))
    cm.addAction("PID", lambda: QGuiApplication.clipboard().setText("\n".join(str(p["pid"]) for p in procs)))
    cm.addAction("Command line", lambda: QGuiApplication.clipboard().setText(
        "\n".join(" ".join(p.get("cmdline") or []) or p["name"] for p in procs)))
    if one:
        m.addSeparator()
        m.addAction(icon("document-properties"), "Properties", lambda: PropertiesDialog(one, parent).exec())
    return m


# --------------------------------------------------------------------------- properties dialog

class PropertiesDialog(QDialog):
    """Like the Windows file Properties sheet for a process: General and Details tabs."""

    def __init__(self, proc, parent=None):
        super().__init__(parent)
        pid = proc["pid"]
        self.setWindowTitle(f"{proc.get('name', pid)} Properties")
        self.setWindowIcon(icon("document-properties"))
        self.resize(560, 520)
        lay = QVBoxLayout(self)
        tabs = QTabWidget()
        lay.addWidget(tabs)
        try:
            p = psutil.Process(pid)
        except psutil.Error:
            p = None

        def safe(fn, default="—"):
            try:
                v = fn()
                return default if v in (None, "") else v
            except Exception:  # noqa: BLE001
                return default

        exe = proc.get("exe") or (safe(p.exe, "") if p else "")
        general = QWidget()
        f = QFormLayout(general)
        f.setLabelAlignment(Qt.AlignRight)

        def row(form, label, value):
            lbl = QLabel(str(value))
            lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
            lbl.setWordWrap(True)
            form.addRow(label + ":", lbl)

        row(f, "Name", proc.get("name", ""))
        row(f, "Location", os.path.dirname(exe) if exe else "—")
        row(f, "File", os.path.basename(exe) if exe else "—")
        size = safe(lambda: os.path.getsize(exe), None) if exe else None
        row(f, "Size", fmt_bytes(size) if size else "—")
        if exe:
            row(f, "Modified", safe(lambda: datetime.datetime.fromtimestamp(os.path.getmtime(exe))
                                    .strftime("%x %X")))
        row(f, "PID", pid)
        row(f, "Parent PID", proc.get("ppid", safe(p.ppid) if p else "—"))
        row(f, "User", proc.get("username", ""))
        ct = proc.get("create_time") or (safe(p.create_time, None) if p else None)
        row(f, "Started", datetime.datetime.fromtimestamp(ct).strftime("%x %X") if ct else "—")
        row(f, "Status", proc.get("status") or (safe(p.status) if p else "—"))
        nice = proc.get("nice")
        row(f, "Priority", f"{priority_name(nice)} (nice {nice})" if nice is not None else "—")
        row(f, "Service / unit", proc.get("service") or proc.get("unit") or "—")
        row(f, "Working folder", safe(p.cwd) if p else "—")
        tabs.addTab(general, "General")

        details = QWidget()
        f2 = QFormLayout(details)
        f2.setLabelAlignment(Qt.AlignRight)
        if p:
            mi = safe(p.memory_full_info, None) or safe(p.memory_info, None)
            if mi and mi != "—":
                row(f2, "Memory (private)", fmt_bytes(getattr(mi, "uss", mi.rss - getattr(mi, "shared", 0))))
                row(f2, "Working set (RSS)", fmt_bytes(mi.rss))
                row(f2, "Virtual size", fmt_bytes(mi.vms))
                row(f2, "Swapped out", fmt_bytes(getattr(mi, "swap", 0)) if hasattr(mi, "swap") else "—")
            row(f2, "Threads", safe(p.num_threads))
            row(f2, "Open files/handles", safe(p.num_fds))
            cpu = safe(p.cpu_times, None)
            if cpu and cpu != "—":
                row(f2, "CPU time", fmt_hms(cpu.user + cpu.system))
            io = safe(p.io_counters, None)
            if io and io != "—":
                row(f2, "Disk read (total)", fmt_bytes(io.read_bytes))
                row(f2, "Disk written (total)", fmt_bytes(io.write_bytes))
            conns = safe(lambda: len(p.net_connections()), "—")
            row(f2, "Network connections", conns)
            row(f2, "Terminal", safe(p.terminal))
        row(f2, "Control group", proc.get("cgroup") or "—")
        tabs.addTab(details, "Details")

        cmd = QPlainTextEdit(" ".join(proc.get("cmdline") or (safe(p.cmdline, []) if p else [])) or "—")
        cmd.setReadOnly(True)
        tabs.addTab(cmd, "Command line")

        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        bb.accepted.connect(self.accept)
        lay.addWidget(bb)
