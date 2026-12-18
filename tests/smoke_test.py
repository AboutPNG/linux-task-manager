#!/usr/bin/env python3
"""Offscreen smoke test. Only touches processes and a user service that this script creates itself.

    QT_QPA_PLATFORM=offscreen python3 tests/smoke_test.py
"""
import os
import signal
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# keep the user's real settings and app history untouched
import tempfile  # noqa: E402
_TMP = tempfile.mkdtemp(prefix="tm-smoke-")
os.environ["TM_HISTORY_FILE"] = os.path.join(_TMP, "app_history.json")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_TMP, "config")

from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

import task_manager  # noqa: E402
from tm import actions  # noqa: E402
from tm.common import systemctl  # noqa: E402

UNIT = "tm-smoke-test.service"
UNIT_PATH = os.path.expanduser(f"~/.config/systemd/user/{UNIT}")
results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))


def pump(app, seconds):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.02)


def wait_for(app, cond, timeout=8):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.05)
    return False


def alive(p):
    return p.poll() is None


def main():
    app = QApplication(sys.argv)
    # auto-confirm dialogs (dummies only!) and never block on static message boxes
    QMessageBox.exec = lambda self: QMessageBox.Ok
    for name in ("warning", "information", "critical"):
        setattr(QMessageBox, name, staticmethod(lambda *a, **k: QMessageBox.Ok))
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
    win = task_manager.MainWindow("processes")
    win.show()
    ok = wait_for(app, lambda: win.sampler.last is not None)
    check("first snapshot arrives", ok)

    # 1. End task (SIGTERM) on our own dummy, through the shared action used by every page
    dummy = subprocess.Popen(["sleep", "1000"])
    win.ctx.refresh()
    wait_for(app, lambda: win.sampler.last and dummy.pid in win.sampler.last["procs"], 5)
    proc = win.sampler.last["procs"].get(dummy.pid)
    check("dummy visible in snapshot", proc is not None and proc["name"] == "sleep")
    actions.end_processes(win.ctx, [proc], "end", win)
    check("End task stops dummy", wait_for(app, lambda: not alive(dummy), 5))

    # 2. Kill (SIGKILL) a dummy that ignores SIGTERM
    stubborn = subprocess.Popen(["bash", "-c", "trap '' TERM; while true; do sleep 1; done"])
    time.sleep(0.3)
    actions.end_processes(win.ctx, [actions.proc_dict(stubborn.pid)], "end", win)
    pump(app, 1.0)
    check("End task leaves a TERM-ignoring dummy running", alive(stubborn))
    actions.end_processes(win.ctx, [actions.proc_dict(stubborn.pid)], "kill", win)
    check("Kill stops it", wait_for(app, lambda: not alive(stubborn), 5))

    # 3. End process tree
    tree = subprocess.Popen(["bash", "-c", "sleep 1000 & sleep 1000 & wait"])
    time.sleep(0.4)
    kids = actions.descendants(tree.pid)
    actions.end_processes(win.ctx, [actions.proc_dict(tree.pid)], "tree", win)
    gone = wait_for(app, lambda: not alive(tree) and not any(actions.psutil.pid_exists(k) and
                    actions.psutil.Process(k).status() != "zombie" for k in kids), 5)
    check("End process tree stops parent and children", gone, f"children {kids}")

    # 4. Suspend / resume / priority on a dummy
    d2 = subprocess.Popen(["sleep", "1000"])
    time.sleep(0.2)
    actions.end_processes(win.ctx, [actions.proc_dict(d2.pid)], "suspend", win)
    ok = wait_for(app, lambda: actions.psutil.Process(d2.pid).status() == "stopped", 3)
    check("Suspend", ok)
    actions.end_processes(win.ctx, [actions.proc_dict(d2.pid)], "resume", win)
    ok = wait_for(app, lambda: actions.psutil.Process(d2.pid).status() != "stopped", 3)
    check("Resume", ok)
    actions.change_priority(win.ctx, [actions.proc_dict(d2.pid)], 5, win)
    ok = wait_for(app, lambda: actions.psutil.Process(d2.pid).nice() == 5, 3)
    check("Set priority (Below normal)", ok)
    d2.kill()

    # 5. Safety rails
    check("PID 1 refused", not actions.end_processes(win.ctx, [actions.proc_dict(1)], "kill", win))
    me = actions.proc_dict(os.getpid())
    check("self refused", not actions.end_processes(win.ctx, [me], "kill", win))
    w = actions.process_warnings({"pid": 999999, "name": "plasmashell", "uid": os.getuid()})
    check("plasmashell gets a warning", bool(w))

    # 6. Harmless user service: start / restart / stop through the Services page (or systemctl helper)
    os.makedirs(os.path.dirname(UNIT_PATH), exist_ok=True)
    with open(UNIT_PATH, "w") as f:
        f.write("[Unit]\nDescription=Task Manager smoke test (harmless)\n\n"
                "[Service]\nExecStart=/usr/bin/sleep infinity\n")
    systemctl("user", "daemon-reload")
    try:
        def state():
            return systemctl("user", "is-active", UNIT).stdout.strip()
        page = win.pages["services"]
        key = ("user", UNIT)
        page.reload()
        check("Services page lists the dummy unit", wait_for(app, lambda: key in page.data, 15))
        page.act("start", [key])
        check(f"Services page starts {UNIT}", wait_for(app, lambda: state() == "active", 10))
        wait_for(app, lambda: page.data.get(key, {}).get("active") == "active", 10)
        page.act("restart", [key])
        pump(app, 1.0)
        check(f"Services page restarts {UNIT}", wait_for(app, lambda: state() == "active", 10))
        page.act("stop", [key])
        check(f"Services page stops {UNIT}", wait_for(app, lambda: state() in ("inactive", "failed"), 10))
    finally:
        systemctl("user", "stop", UNIT)
        os.remove(UNIT_PATH)
        systemctl("user", "daemon-reload")

    # 7. Every page renders and survives a few snapshots
    for key in list(win.pages):
        win.goto(key, {})
        pump(app, 0.3)
        check(f"page {key} loads", type(win.pages[key]).__name__ != "PlaceholderPage")

    win.close()
    pump(app, 0.5)
    failed = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
