#!/usr/bin/env python3
"""Task Manager for Linux: a Windows 11-style task manager (PySide6 + psutil).

Run:          python3 task_manager.py
Start page:   python3 task_manager.py --page performance
Install:      python3 task_manager.py --install     app-menu launcher, Ctrl+Shift+Esc, taskbar pin
                                                    (--no-shortcut, --no-pin; --uninstall removes all)
Checks:       python3 task_manager.py --check                  print what the sampler sees, no window
Screenshots:  python3 task_manager.py --screenshot OUT_DIR     render every page to OUT_DIR/<page>.png
              (use with QT_QPA_PLATFORM=offscreen; add --only processes,details for some pages)
"""
import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import QEvent, QProcess, QSize, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QAction, QIcon, QImageReader, QKeySequence, QPixmap, QShortcut  # noqa: E402
from PySide6.QtNetwork import QLocalServer, QLocalSocket  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
    QFormLayout, QFrame, QScrollArea,
    QGroupBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow,
    QMessageBox, QPushButton, QStackedWidget, QVBoxLayout, QWidget,
)

from tm import APP_ID, APP_NAME, VERSION  # noqa: E402
from tm.common import (  # noqa: E402
    UPDATE_SPEEDS, command_button, icon, page_header, run_task, set_setting, setting,
)
from tm import themes  # noqa: E402
from tm.context import AppContext  # noqa: E402
from tm.sampler import SamplerController  # noqa: E402

# (key, module, fallback title, theme icon) in Windows 11 order. Each module provides `Page`.
PAGES = [
    ("processes", "tm.page_processes", "Processes", "view-list-tree"),
    ("performance", "tm.page_performance", "Performance", "utilities-system-monitor"),
    ("history", "tm.page_history", "App history", "view-history"),
    ("startup", "tm.page_startup", "Startup apps", "system-run"),
    ("users", "tm.page_users", "Users", "system-users"),
    ("details", "tm.page_details", "Details", "view-list-details"),
    ("services", "tm.page_services", "Services", "preferences-system-services"),
]

def _socket_name():
    rt = os.environ.get("XDG_RUNTIME_DIR")
    if rt and os.path.isdir(rt):
        return os.path.join(rt, f"{APP_ID}.sock")
    return f"{APP_ID}-{os.getuid()}"


SOCKET_NAME = _socket_name()
THEME_STATE = {"key": "default", "temporary": False}  # current theme (temporary: --theme override)
WINDOW = {"win": None}  # the live main window (replaced when the theme changes)


# --------------------------------------------------------------------------- run new task

class RunDialog(QDialog):
    """'Create new task' dialog, like Windows' Run box."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Create new task")
        self.setWindowIcon(icon("system-run"))
        lay = QVBoxLayout(self)
        row = QHBoxLayout()
        ic = QLabel()
        ic.setPixmap(icon("system-run").pixmap(40, 40))
        row.addWidget(ic, 0, Qt.AlignTop)
        row.addWidget(QLabel("Type the name of a program, folder, document or website, and it will be "
                             "opened for you."), 1)
        lay.addLayout(row)
        form = QFormLayout()
        self.edit = QComboBox()
        self.edit.setEditable(True)
        self.edit.setInsertPolicy(QComboBox.NoInsert)
        hist = setting("run_history", []) or []
        if isinstance(hist, str):
            hist = [hist]
        self.edit.addItems(hist)
        self.edit.setCurrentText(hist[0] if hist else "")
        self.edit.lineEdit().selectAll()
        self.edit.setMinimumWidth(380)
        form.addRow("Open:", self.edit)
        lay.addLayout(form)
        self.admin = QCheckBox("Create this task with administrative privileges")
        lay.addWidget(self.admin)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        browse = bb.addButton("Browse…", QDialogButtonBox.ActionRole)
        browse.clicked.connect(self.browse)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def browse(self):
        path, _ = QFileDialog.getOpenFileName(self, "Browse", os.path.expanduser("~"))
        if path:
            self.edit.setCurrentText(shlex.quote(path))

    def command(self):
        return self.edit.currentText().strip()


_URL_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://\S+$")


def _spawn_detached(argv):
    """Launch argv detached without leaving zombie child processes."""
    if QApplication.instance() is not None:
        ok = QProcess.startDetached(argv[0], argv[1:])
        if ok:
            return
        raise OSError(f"Could not start '{argv[0]}'")
    subprocess.Popen(argv, start_new_session=True, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def launch_command(text, admin=False):
    """Start a program/file/URL detached. Returns (ok, message)."""
    text = (text or "").strip()
    if not text:
        return False, "Nothing to run"
    expanded = os.path.expanduser(os.path.expandvars(text))
    try:
        if _URL_RE.match(text):
            argv = ["xdg-open", text]
        else:
            tokens = shlex.split(expanded)
            if not tokens:
                return False, "Nothing to run"
            single = os.path.expanduser(tokens[0])
            if len(tokens) == 1 and (os.path.isdir(single) or (
                    os.path.exists(single) and not os.access(single, os.X_OK))):
                argv = ["xdg-open", single]
            else:
                argv = [single] + tokens[1:]
                if not shutil.which(argv[0]) and not os.path.exists(argv[0]):
                    return False, f"Could not find '{argv[0]}'. Make sure you typed the name correctly."
        if admin:
            env_vars = [f"{k}={os.environ[k]}"
                        for k in ("DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR")
                        if os.environ.get(k)]
            argv = ["pkexec", "env"] + env_vars + argv
        _spawn_detached(argv)
        return True, f"Started: {text}"
    except (OSError, ValueError) as e:
        return False, str(e)


# --------------------------------------------------------------------------- settings page

class _ImageDropList(QListWidget):
    """Thumbnail list of theme pictures that also accepts drag-and-drop image files."""

    def __init__(self, on_drop, parent=None):
        super().__init__(parent)
        self._on_drop = on_drop
        self.setAcceptDrops(True)
        self.setIconSize(QSize(40, 40))
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setMaximumHeight(136)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
        else:
            super().dragEnterEvent(e)

    def dragMoveEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
        else:
            super().dragMoveEvent(e)

    def dropEvent(self, e):
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if paths:
            e.acceptProposedAction()
            self._on_drop(paths)
        else:
            super().dropEvent(e)


def _thumb_icon(path):
    """Small preview icon for a user image/GIF without decoding full resolution."""
    reader = QImageReader(path)
    reader.setAutoTransform(True)
    sz = reader.size()
    if sz.isValid() and not sz.isEmpty():
        reader.setScaledSize(sz.scaled(QSize(40, 40), Qt.KeepAspectRatio))
    img = reader.read()
    if not img.isNull():
        return QIcon(QPixmap.fromImage(img))
    return icon("image-x-generic")


class SettingsPage(QWidget):
    title = "Settings"
    icon_name = "configure"
    searchable = False

    def __init__(self, ctx, window):
        super().__init__()
        self.ctx, self.win = ctx, window
        outer = QVBoxLayout(self)
        outer.addWidget(page_header("Settings"))
        # the option groups scroll, so they are never squashed in a short window
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        inner = QWidget()
        inner.setObjectName("settingsInner")
        inner.setAutoFillBackground(False)
        scroll.viewport().setAutoFillBackground(False)
        scroll.setWidget(inner)
        outer.addWidget(scroll, 1)
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(0, 0, 8, 0)

        g = QGroupBox("Theme")
        gl = QFormLayout(g)
        self.theme = QComboBox()
        for key, label, desc in themes.available():
            self.theme.addItem(label, key)
            self.theme.setItemData(self.theme.count() - 1, desc, Qt.ToolTipRole)
        self.theme.setCurrentIndex(max(0, self.theme.findData(THEME_STATE["key"])))
        self.theme_desc = QLabel()
        self.theme_desc.setWordWrap(True)
        self.theme_desc.setEnabled(False)
        row = QHBoxLayout()
        row.addWidget(self.theme, 1)
        self.theme_import = QPushButton(icon("document-import", "insert-image", "list-add"), "Import images…")
        self.theme_import.setToolTip("Choose pictures or GIFs to copy directly into this theme")
        self.theme_import.clicked.connect(self.import_theme_images)
        row.addWidget(self.theme_import)
        self.theme_folder = QPushButton(icon("folder-pictures", "folder"), "Open folder…")
        self.theme_folder.setToolTip("Open this theme's picture folder in your file manager")
        self.theme_folder.clicked.connect(self.open_theme_folder)
        row.addWidget(self.theme_folder)
        gl.addRow("Theme:", row)
        gl.addRow("", self.theme_desc)
        self.theme_anim = QCheckBox("Play theme animations (GIFs)")
        self.theme_anim.setChecked(themes.animations_enabled())
        self.theme_anim.toggled.connect(self.on_theme_anim)
        gl.addRow("", self.theme_anim)

        # Inline picture manager (drag-and-drop + remove) for themes supporting custom art
        self.pic_box = QWidget()
        pl = QVBoxLayout(self.pic_box)
        pl.setContentsMargins(0, 4, 0, 0)
        pl.setSpacing(4)
        self.pic_hint = QLabel("Custom pictures (drag & drop images or GIFs here, or click Import images…):")
        self.pic_hint.setWordWrap(True)
        self.pic_hint.setEnabled(False)
        pl.addWidget(self.pic_hint)
        self.pic_list = _ImageDropList(self._import_paths)
        self.pic_list.itemSelectionChanged.connect(self._update_pic_buttons)
        pl.addWidget(self.pic_list)
        prow = QHBoxLayout()
        prow.setContentsMargins(0, 0, 0, 0)
        self.pic_remove = QPushButton(icon("edit-delete", "list-remove"), "Remove selected")
        self.pic_remove.setEnabled(False)
        self.pic_remove.clicked.connect(self.remove_selected_images)
        prow.addWidget(self.pic_remove)
        prow.addStretch(1)
        pl.addLayout(prow)
        gl.addRow("Pictures:", self.pic_box)

        self._update_theme_desc()
        self.theme.currentIndexChanged.connect(self.on_theme_changed)
        lay.addWidget(g)

        g = QGroupBox("Default start page")
        gl = QFormLayout(g)
        self.start_page = QComboBox()
        for key, _m, title, _i in PAGES:
            self.start_page.addItem(title, key)
        self.start_page.setCurrentIndex(max(0, self.start_page.findData(setting("start_page", "processes"))))
        self.start_page.currentIndexChanged.connect(
            lambda: set_setting("start_page", self.start_page.currentData()))
        gl.addRow("Start page:", self.start_page)
        lay.addWidget(g)

        g = QGroupBox("Real time update speed")
        gl = QFormLayout(g)
        self.speed = QComboBox()
        for key, label in (("high", "High (every half second)"), ("normal", "Normal (every second)"),
                           ("low", "Low (every 4 seconds)"), ("paused", "Paused")):
            self.speed.addItem(label, key)
        self.speed.setCurrentIndex(max(0, self.speed.findData(setting("update_speed", "normal"))))
        self.speed.currentIndexChanged.connect(lambda: self.win.set_update_speed(self.speed.currentData()))
        gl.addRow("Update speed:", self.speed)
        lay.addWidget(g)

        g = QGroupBox("Window management")
        gl = QVBoxLayout(g)
        self.on_top = QCheckBox("Always on top")
        self.on_top.setChecked(setting("always_on_top", False, bool))
        if QApplication.instance() and QApplication.instance().platformName() == "wayland":
            self.on_top.setToolTip(
                "Most Wayland compositors ignore client always-on-top requests. "
                "Use your window titlebar menu to keep this window above others instead.")
        self.on_top.toggled.connect(self.win.set_always_on_top)
        self.min_on_use = QCheckBox("Minimize on use (when you use Run new task or Switch to)")
        self.min_on_use.setChecked(setting("minimize_on_use", False, bool))
        self.min_on_use.toggled.connect(lambda v: set_setting("minimize_on_use", v))
        gl.addWidget(self.on_top)
        gl.addWidget(self.min_on_use)
        lay.addWidget(g)

        g = QGroupBox("Other options")
        gl = QVBoxLayout(g)
        self.kthreads = QCheckBox("Show kernel threads in Processes")
        self.kthreads.setChecked(setting("show_kernel_threads", False, bool))
        self.kthreads.toggled.connect(lambda v: (set_setting("show_kernel_threads", v), ctx.refresh()))
        self.history_all = QCheckBox("Show history for all processes (App history)")
        self.history_all.setChecked(setting("history_all_processes", False, bool))
        self.history_all.toggled.connect(lambda v: (set_setting("history_all_processes", v), ctx.refresh()))
        gl.addWidget(self.kthreads)
        gl.addWidget(self.history_all)
        lay.addWidget(g)

        g = QGroupBox("Keyboard shortcut and taskbar")
        gl = QVBoxLayout(g)
        self.shortcut_lbl = QLabel("Checking global shortcut…")
        self.shortcut_lbl.setWordWrap(True)
        self.shortcut_btn = QPushButton(icon("preferences-desktop-keyboard-shortcut", "input-keyboard"),
                                        "Open Task Manager with Ctrl+Shift+Esc")
        self.shortcut_btn.clicked.connect(self.install_shortcut)
        gl.addWidget(self.shortcut_lbl)
        gl.addWidget(self.shortcut_btn, 0, Qt.AlignLeft)
        self.pin_btn = QPushButton(icon("pin", "window-pin", "list-add"), "Pin Task Manager to the taskbar")
        self.pin_btn.setToolTip("Adds Task Manager to the taskbar. Right-click its icon there to open a page directly.")
        self.pin_btn.clicked.connect(self.pin_taskbar)
        gl.addWidget(self.pin_btn, 0, Qt.AlignLeft)
        lay.addWidget(g)
        self._shortcut_loaded = False

        about = QLabel(f"{APP_NAME} {VERSION} for Linux · PySide6 + psutil")
        about.setEnabled(False)
        lay.addWidget(about)
        lay.addStretch(1)

    def on_shown(self):
        if not self._shortcut_loaded:
            self._shortcut_loaded = True
            self.update_shortcut_label()
        self._refresh_pic_list()

    def _update_theme_desc(self):
        key = self.theme.currentData()
        th = themes.get(key)
        self.theme_desc.setText(th.description)
        has_pics = key in themes.CUSTOM_IMAGE_THEMES
        self.theme_import.setVisible(has_pics)
        self.theme_folder.setVisible(has_pics)
        self.theme_anim.setVisible(has_pics)
        self.pic_box.setVisible(has_pics)
        if has_pics:
            self._refresh_pic_list()

    def _refresh_pic_list(self):
        key = self.theme.currentData()
        if key not in themes.CUSTOM_IMAGE_THEMES:
            return
        self.pic_list.clear()
        imgs = themes.user_images(key)
        if not imgs:
            it = QListWidgetItem("Using built-in art (import or drop images/GIFs here to customize)")
            it.setFlags(Qt.NoItemFlags)
            self.pic_list.addItem(it)
        else:
            for p in imgs:
                it = QListWidgetItem(_thumb_icon(p), os.path.basename(p))
                it.setData(Qt.UserRole, p)
                it.setToolTip(p)
                self.pic_list.addItem(it)
        self._update_pic_buttons()

    def _update_pic_buttons(self):
        sel = [it for it in self.pic_list.selectedItems() if it.data(Qt.UserRole)]
        self.pic_remove.setEnabled(bool(sel))

    def _import_paths(self, paths):
        key = self.theme.currentData()
        if key not in themes.CUSTOM_IMAGE_THEMES or not paths:
            return
        copied, errors = themes.import_user_images(key, paths)
        if copied:
            if not getattr(self.win, "_pic_watch", None):
                self.win._watch_theme_pictures()
            if getattr(self.win, "_pic_timer", None):
                self.win._pic_timer.stop()
            self.ctx.status(f"Imported {len(copied)} image{'s' if len(copied) != 1 else ''} into {themes.get(key).label}")
            if key == THEME_STATE["key"]:
                QTimer.singleShot(0, lambda: self.win.switch_theme(key, force=True))
            else:
                self._refresh_pic_list()
        if errors:
            QMessageBox.warning(self, "Import images", "\n".join(errors[:10]))

    def import_theme_images(self):
        key = self.theme.currentData()
        if key not in themes.CUSTOM_IMAGE_THEMES:
            return
        start_dir = os.path.expanduser("~/Pictures")
        if not os.path.isdir(start_dir):
            start_dir = os.path.expanduser("~")
        filt = "Images & GIFs (*.png *.jpg *.jpeg *.gif *.webp *.svg *.apng);;All files (*)"
        paths, _ = QFileDialog.getOpenFileNames(
            self, f"Import images for {themes.get(key).label} theme", start_dir, filt)
        if paths:
            self._import_paths(paths)

    def remove_selected_images(self):
        key = self.theme.currentData()
        paths = [it.data(Qt.UserRole) for it in self.pic_list.selectedItems() if it.data(Qt.UserRole)]
        if not paths:
            return
        removed = sum(1 for p in paths if themes.remove_user_image(key, p))
        if removed:
            if getattr(self.win, "_pic_timer", None):
                self.win._pic_timer.stop()
            self.ctx.status(f"Removed {removed} image{'s' if removed != 1 else ''}")
            if key == THEME_STATE["key"]:
                QTimer.singleShot(0, lambda: self.win.switch_theme(key, force=True))
            else:
                self._refresh_pic_list()

    def on_theme_changed(self):
        self._update_theme_desc()
        key = self.theme.currentData()
        QTimer.singleShot(0, lambda: self.win.switch_theme(key))  # rebuilds the window

    def on_theme_anim(self, on):
        set_setting("theme_animations", bool(on))
        QTimer.singleShot(0, lambda: self.win.switch_theme(THEME_STATE["key"], force=True))

    def open_theme_folder(self):
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        d = themes.ensure_user_dir(self.theme.currentData())
        if not getattr(self.win, "_pic_watch", None):
            self.win._watch_theme_pictures()  # the folder may not have existed before
        QDesktopServices.openUrl(QUrl.fromLocalFile(d))

    def update_shortcut_label(self):
        from tm import launcher

        def done(cur):
            try:
                self.shortcut_lbl.setText(f"Current global shortcut: <b>{cur}</b>" if cur else
                                          "No global shortcut is set yet.")
            except RuntimeError:
                pass

        run_task(launcher.current_shortcut, done=done)

    def pin_taskbar(self):
        from tm import launcher
        self.pin_btn.setEnabled(False)
        self.ctx.status("Pinning Task Manager to taskbar…", 5000)

        def done(res):
            ok, msg = res
            try:
                self.pin_btn.setEnabled(True)
                (QMessageBox.information if ok else QMessageBox.warning)(self, APP_NAME, msg)
            except RuntimeError:
                pass

        def failed(err):
            try:
                self.pin_btn.setEnabled(True)
                QMessageBox.warning(self, APP_NAME, err)
            except RuntimeError:
                pass

        run_task(launcher.pin_to_taskbar, done=done, failed=failed)

    def install_shortcut(self):
        from tm import launcher
        self.shortcut_btn.setEnabled(False)
        self.ctx.status("Setting Ctrl+Shift+Esc shortcut…", 10000)

        def done(res):
            ok, msg = res
            try:
                self.shortcut_btn.setEnabled(True)
                (QMessageBox.information if ok else QMessageBox.warning)(self, APP_NAME, msg)
                self.update_shortcut_label()
            except RuntimeError:
                pass

        def failed(err):
            try:
                self.shortcut_btn.setEnabled(True)
                QMessageBox.warning(self, APP_NAME, err)
            except RuntimeError:
                pass

        run_task(launcher.install, True, done=done, failed=failed)

    def on_snapshot(self, snap):
        pass


# --------------------------------------------------------------------------- main window

class PlaceholderPage(QWidget):
    searchable = False

    def __init__(self, title, error):
        super().__init__()
        self.title = title
        lay = QVBoxLayout(self)
        lay.addWidget(page_header(title))
        lbl = QLabel(f"This page could not be loaded:\n{error}")
        lbl.setWordWrap(True)
        lay.addWidget(lbl)
        lay.addStretch(1)

    def on_snapshot(self, snap):
        pass


class MainWindow(QMainWindow):
    def __init__(self, start_page=None):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(icon("utilities-system-monitor", "ksysguard", "system-monitor"))
        self.resize(1180, 760)
        self.setMinimumSize(QSize(720, 480))

        speed = setting("update_speed", "normal")
        self.sampler = SamplerController(UPDATE_SPEEDS.get(speed, 1000), self)
        self.ctx = AppContext(self.sampler, self)
        self.ctx.window = self

        central = QWidget()
        central.setObjectName("body")
        self.body = central
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # top bar: menu button + app name + search box (Windows 11 title-bar style)
        top = QWidget()
        top.setObjectName("topBar")
        tl = QHBoxLayout(top)
        tl.setContentsMargins(8, 6, 8, 6)
        self.nav_toggle = command_button("", "application-menu", "Open or close navigation",
                                         self.toggle_nav)
        tl.addWidget(self.nav_toggle)
        app_lbl = QLabel(APP_NAME)
        app_lbl.setObjectName("appTitle")
        tl.addWidget(app_lbl)
        self.top_bar = top
        self.top_bar_art = QHBoxLayout()  # themes put art here (between the title and the search box)
        self.top_bar_art.setContentsMargins(0, 0, 0, 0)
        tl.addLayout(self.top_bar_art)
        tl.addStretch(1)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Type a name, publisher, or PID to search")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icon("edit-find", "search"), QLineEdit.LeadingPosition)
        self.search.setMinimumWidth(360)
        self.search.textChanged.connect(self.on_search)
        tl.addWidget(self.search)
        tl.addStretch(1)
        self.run_btn = command_button("Run new task", "system-run", "Run new task (Ctrl+N)", self.run_new_task)
        tl.addWidget(self.run_btn)
        outer.addWidget(top)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        outer.addLayout(body, 1)

        # left navigation rail
        self.nav = QListWidget()
        self.nav.setObjectName("navRail")
        self.nav.setIconSize(QSize(20, 20))
        self.nav.setFrameShape(QListWidget.NoFrame)
        self.nav.setFixedWidth(200)
        self.nav.setSpacing(1)
        self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        nav_col = QWidget()
        nav_col.setObjectName("navColumn")
        ncl = QVBoxLayout(nav_col)
        ncl.setContentsMargins(0, 0, 0, 0)
        ncl.setSpacing(0)
        ncl.addWidget(self.nav, 1)
        self.nav_footer_widget = QWidget()
        self.nav_footer_widget.setObjectName("navFooter")
        self.nav_footer = QVBoxLayout(self.nav_footer_widget)  # themes put art here (under the nav)
        self.nav_footer.setContentsMargins(0, 0, 0, 0)
        ncl.addWidget(self.nav_footer_widget)
        self.nav_column = nav_col
        body.addWidget(nav_col)
        self.stack = QStackedWidget()
        body.addWidget(self.stack, 1)

        self.pages = {}
        for key, module, title, ic in PAGES:
            page = self._load_page(module, title)
            self._add_page(key, page, getattr(page, "title", title), getattr(page, "icon_name", ic))
        self.nav.addItem(QListWidgetItem(""))  # spacer
        spacer = self.nav.item(self.nav.count() - 1)
        spacer.setFlags(Qt.NoItemFlags)
        spacer.setSizeHint(QSize(10, 24))
        self.settings_page = SettingsPage(self.ctx, self)
        self._add_page("settings", self.settings_page, "Settings", "configure")
        self.nav.currentRowChanged.connect(self.on_nav)

        self.sampler.snapshot.connect(self.on_snapshot)
        self.ctx.navigate.connect(self.goto)
        self.ctx.status_message.connect(lambda m, ms: self.statusBar().showMessage(m, ms))

        # shortcuts and menu actions
        QShortcut(QKeySequence("Ctrl+N"), self, self.run_new_task)
        QShortcut(QKeySequence("Ctrl+F"), self, lambda: (self.search.setFocus(), self.search.selectAll()))
        QShortcut(QKeySequence("F5"), self, self.ctx.refresh)
        for i in range(min(len(PAGES), 7)):
            QShortcut(QKeySequence(f"Ctrl+{i + 1}"), self, lambda i=i: self.goto(PAGES[i][0], {}))

        self.status_counts = QLabel()
        self.statusBar().addPermanentWidget(self.status_counts)
        self.statusBar().showMessage("Loading…")
        self.set_always_on_top(setting("always_on_top", False, bool), save=False)
        self.goto(start_page or setting("start_page", "processes"), {})
        themes.decorate(self, THEME_STATE["key"])
        self._watch_theme_pictures()
        self.sampler.refresh_now()

    def _load_page(self, module, title):
        import importlib
        import traceback
        try:
            mod = importlib.import_module(module)
            return mod.Page(self.ctx)
        except Exception as e:  # noqa: BLE001 - a broken page must not take the app down
            traceback.print_exc()
            return PlaceholderPage(title, f"{type(e).__name__}: {e}")

    def _add_page(self, key, page, title, ic):
        self.pages[key] = page
        self.stack.addWidget(page)
        item = QListWidgetItem(icon(ic, "application-x-executable"), title)
        item.setData(Qt.UserRole, key)
        item.setSizeHint(QSize(180, 38))
        item.setToolTip(title)
        self.nav.addItem(item)

    def toggle_nav(self):
        narrow = self.nav.width() > 60
        self.nav.setFixedWidth(52 if narrow else 200)
        self.nav_footer_widget.setVisible(not narrow)
        for i in range(self.nav.count()):
            it = self.nav.item(i)
            key = it.data(Qt.UserRole)
            if key:
                it.setText("" if narrow else self.pages[key].title if hasattr(self.pages[key], "title")
                           else key)

    def current_key(self):
        it = self.nav.currentItem()
        return it.data(Qt.UserRole) if it else None

    def on_nav(self, row):
        it = self.nav.item(row)
        key = it.data(Qt.UserRole) if it else None
        if not key:
            return
        page = self.pages[key]
        self.stack.setCurrentWidget(page)
        searchable = getattr(page, "searchable", False)
        self.search.setEnabled(searchable)
        if searchable and hasattr(page, "set_filter"):
            page.set_filter(self.search.text())
        if hasattr(page, "on_shown"):
            page.on_shown()
        if self.sampler.last is not None:
            try:
                page.on_snapshot(self.sampler.last)
            except Exception as e:  # noqa: BLE001
                print(f"{key}.on_snapshot failed: {e}", file=sys.stderr)

    def goto(self, key, kw):
        for i in range(self.nav.count()):
            if self.nav.item(i).data(Qt.UserRole) == key:
                self.nav.setCurrentRow(i)
                break
        page = self.pages.get(key)
        if page is None:
            return
        if "pid" in kw and hasattr(page, "select_pid"):
            QTimer.singleShot(0, lambda: page.select_pid(kw["pid"]))
        if "unit" in kw and hasattr(page, "select_unit"):
            QTimer.singleShot(0, lambda: page.select_unit(kw["unit"]))

    def on_search(self, text):
        page = self.stack.currentWidget()
        if getattr(page, "searchable", False) and hasattr(page, "set_filter"):
            page.set_filter(text)
        self.ctx.filter_changed.emit(text)

    def on_snapshot(self, snap):
        for key, page in self.pages.items():
            try:
                page.on_snapshot(snap)
            except Exception as e:  # noqa: BLE001 - keep the other pages updating
                import traceback
                traceback.print_exc()
                self.statusBar().showMessage(f"{key}: {type(e).__name__}: {e}", 5000)
        c = snap["counts"]
        self.status_counts.setText(f"Processes: {c['processes']}   CPU: {snap['cpu']['total']:.0f}%   "
                                   f"Memory: {snap['mem']['percent']:.0f}%")
        if self.statusBar().currentMessage() == "Loading…":
            self.statusBar().clearMessage()

    # ---- options
    def set_update_speed(self, key):
        set_setting("update_speed", key)
        self.sampler.set_interval(UPDATE_SPEEDS.get(key, 1000))
        self.statusBar().showMessage("Updates paused (press F5 to refresh)" if key == "paused" else
                                     f"Update speed: {key}", 4000)

    def set_always_on_top(self, on, save=True):
        on = bool(on)
        if save:
            set_setting("always_on_top", on)
        if bool(self.windowFlags() & Qt.WindowStaysOnTopHint) == on:
            return
        app = QApplication.instance()
        if app is not None and app.platformName() == "wayland":
            # KWin Wayland ignores client WindowStaysOnTopHint; avoid recreating the native surface.
            if save and on:
                self.statusBar().showMessage(
                    "On Wayland, use the titlebar menu → More Actions → Keep Above Others.", 6000)
            return
        visible = self.isVisible()
        self.setWindowFlag(Qt.WindowStaysOnTopHint, on)
        if visible:
            self.show()

    def run_new_task(self):
        dlg = RunDialog(self)
        if dlg.exec() != QDialog.Accepted:
            return
        text = dlg.command()
        ok, msg = launch_command(text, dlg.admin.isChecked())
        if ok:
            hist = [h for h in (setting("run_history", []) or []) if h != text]
            set_setting("run_history", [text] + hist[:19])
            self.statusBar().showMessage(msg, 5000)
            if setting("minimize_on_use", False, bool):
                self.showMinimized()
        else:
            QMessageBox.warning(self, "Create new task", msg)

    def switch_theme(self, key, force=False):
        """Apply theme `key` and rebuild the window (pages read their colors when built)."""
        if key == THEME_STATE["key"] and not force:
            return
        if not THEME_STATE.get("temporary"):
            set_setting("theme", key)
        THEME_STATE["key"] = key
        self.sampler.stop()
        app = QApplication.instance()
        themes.apply(app, key, STYLE)
        page = self.current_key() or "processes"
        geo, state = self.saveGeometry(), self.windowState()
        new = MainWindow(page)
        new.restoreGeometry(geo)
        new.setWindowState(state)
        WINDOW["win"] = new
        new.show()
        self.close()
        self.deleteLater()

    def _watch_theme_pictures(self):
        """Reload the theme when the user adds/removes pictures in its folder."""
        from PySide6.QtCore import QFileSystemWatcher
        key = THEME_STATE["key"]
        if key not in themes.CUSTOM_IMAGE_THEMES:
            return
        d = themes.user_dir(key)
        if not os.path.isdir(d):
            return
        self._pic_watch = QFileSystemWatcher([d], self)
        self._pic_timer = QTimer(self)
        self._pic_timer.setSingleShot(True)
        self._pic_timer.setInterval(2000)  # wait until copying has finished
        self._pic_timer.timeout.connect(lambda: self.switch_theme(key, force=True))
        self._pic_watch.directoryChanged.connect(lambda *_: self._pic_timer.start())

    def handle_message(self, data):
        """Message from a second launch: JSON {action, page, token} or 'raise [page=<key>]'."""
        text = bytes(data).decode(errors="replace").strip()
        if not text:
            return
        page_key, token = None, ""
        if text.startswith("{"):
            try:
                msg = json.loads(text)
                page_key = msg.get("page")
                token = msg.get("token") or ""
            except ValueError:
                pass
        else:
            if "page=" in text:
                page_key = text.split("page=", 1)[1].split()[0]
        self.bring_to_front(token=token)
        if page_key and page_key in self.pages:
            self.goto(page_key, {})

    def bring_to_front(self, token=""):
        if token:
            os.environ["XDG_ACTIVATION_TOKEN"] = token
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        self.setWindowState((self.windowState() & ~Qt.WindowMinimized) | Qt.WindowActive)
        self.raise_()
        self.activateWindow()

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == QEvent.WindowStateChange and not self.isMinimized() and self.sampler.last is not None:
            page = self.stack.currentWidget()
            if page is not None and hasattr(page, "on_snapshot"):
                QTimer.singleShot(0, lambda p=page: p.on_snapshot(self.sampler.last)
                                  if self.sampler.last is not None else None)

    def closeEvent(self, e):
        self.sampler.stop()
        if getattr(self, "_pic_timer", None):
            self._pic_timer.stop()
        for page in self.pages.values():
            if hasattr(page, "shutdown"):
                try:
                    page.shutdown()
                except Exception:  # noqa: BLE001
                    pass
        self.ctx.window = None
        if hasattr(self, "settings_page"):
            self.settings_page.win = None
        super().closeEvent(e)


# --------------------------------------------------------------------------- styling

STYLE = """
#navRail { background: palette(window); border: none; padding: 4px; }
#navRail::item { border-radius: 6px; padding: 6px 8px; }
#navRail::item:selected { background: palette(midlight); color: palette(window-text); }
#navRail::item:hover:!selected { background: palette(alternate-base); }
#topBar { border-bottom: 1px solid palette(midlight); }
QTreeView, QTableView { border: none; }
QHeaderView::section { padding: 4px 6px; }
"""


# --------------------------------------------------------------------------- entry points

def check():
    import time
    from tm.common import fmt_bytes
    from tm.sampler import Sampler
    s = Sampler()
    s.sample()
    time.sleep(1)
    snap = s.sample()
    st = snap["static"]
    print(f"{st['os']} · kernel {st['kernel']} · {st['cpu']['model']}")
    print(f"CPU {snap['cpu']['total']:.1f}%  RAM {fmt_bytes(snap['mem']['used'])}/{fmt_bytes(snap['mem']['total'])}"
          f"  processes {snap['counts']['processes']}  threads {snap['counts']['threads']}")
    for d in snap["disks"]:
        print(f"disk  {d['label']}: {d['model']} {d['type']} {fmt_bytes(d['capacity'])} active {d['active']:.0f}%")
    for n in snap["nets"]:
        print(f"net   {n['name']} {n['kind']} up={n['up']} {n['speed_mbps']} Mbps")
    for g in snap["gpus"]:
        print(f"gpu   {g['index']} {g['name']} {g['util']:.0f}% {fmt_bytes(g['mem_used'])}/{fmt_bytes(g['mem_total'])} {g['temp']}°C")
    from collections import Counter
    print("groups", dict(Counter(p["group"] for p in snap["procs"].values())))
    return 0


def screenshot_all(holder, app, out_dir, only=None):
    os.makedirs(out_dir, exist_ok=True)
    keys = [k for k, *_ in PAGES] + ["settings"]
    if only:
        keys = [k for k in keys if k in only]
    state = {"i": 0}

    def step():
        if state["i"] >= len(keys):
            app.quit()
            return
        key = keys[state["i"]]
        holder["win"].goto(key, {})
        QTimer.singleShot(700, lambda: (holder["win"].grab().save(os.path.join(out_dir, f"{key}.png")),
                                        print("saved", key), state.update(i=state["i"] + 1), step()))
    QTimer.singleShot(3500, step)  # let a few samples arrive so graphs have data


def _parse_args(argv):
    p = argparse.ArgumentParser(add_help=True, description="Windows 11-style Task Manager for Linux")
    p.add_argument("--check", action="store_true", help="Print sampler check output and exit")
    p.add_argument("--install", action="store_true", help="Install launcher, shortcut and taskbar pin")
    p.add_argument("--no-shortcut", action="store_true", help="With --install, skip global shortcut")
    p.add_argument("--no-pin", action="store_true", help="With --install, skip pinning to taskbar")
    p.add_argument("--uninstall", action="store_true", help="Remove launcher, shortcut and taskbar pin")
    p.add_argument("--page", default=None, help="Initial page to open")
    p.add_argument("--theme", default=None, help="Try a theme temporarily without saving")
    p.add_argument("--screenshot", default=None, help="Render all pages as PNGs into this directory")
    p.add_argument("--only", default=None, help="With --screenshot, comma-separated page keys")
    return p.parse_known_args(argv[1:])[0]


def main():
    args = _parse_args(sys.argv)
    if args.check:
        return check()
    if args.install:
        from tm import launcher
        ok, msg = launcher.install(set_shortcut=not args.no_shortcut)
        print(msg)
        if not args.no_pin:
            ok2, msg2 = launcher.pin_to_taskbar()
            print(msg2)
            ok = ok and ok2
        return 0 if ok else 1
    if args.uninstall:
        from tm import launcher
        print(launcher.uninstall()[1])
        return 0
    start_page = args.page
    shot_dir = args.screenshot

    app = QApplication(sys.argv)
    if app.platformName() == "offscreen":  # headless screenshots/tests: use an available Qt style
        from PySide6.QtWidgets import QStyleFactory
        from tm.common import xdg_data_dirs
        if not QIcon.themeName() or QIcon.themeName() == "hicolor":
            for ic_theme in ("breeze", "Adwaita", "Papirus"):
                if any(os.path.isdir(os.path.join(d, "icons", ic_theme)) for d in xdg_data_dirs()):
                    QIcon.setThemeName(ic_theme)
                    break
        paths = QIcon.themeSearchPaths() + [os.path.join(d, "icons") for d in xdg_data_dirs()]
        QIcon.setThemeSearchPaths(list(dict.fromkeys(p for p in paths if os.path.isdir(p))))
        styles = {s.lower(): s for s in QStyleFactory.keys()}
        app.setStyle(styles.get("breeze") or styles.get("fusion") or app.style().name())
    app.setApplicationName(APP_NAME)
    app.setOrganizationName("TaskManager")
    app.setDesktopFileName(APP_ID)
    app.setWindowIcon(icon("utilities-system-monitor", "ksysguard"))
    themes.init(app)
    if args.theme:  # try a theme without saving it
        THEME_STATE.update(key=args.theme, temporary=True)
    else:
        THEME_STATE["key"] = setting("theme", "default") or "default"
    if THEME_STATE["key"] not in themes.ORDER:
        THEME_STATE["key"] = "default"
    themes.apply(app, THEME_STATE["key"], STYLE)

    server = None
    if not shot_dir:
        # single instance: a second launch (e.g. Ctrl+Shift+Esc) brings the open window to the front
        # and forwards XDG_ACTIVATION_TOKEN so KWin Wayland actually focuses it
        sock = QLocalSocket()
        sock.connectToServer(SOCKET_NAME)
        if sock.waitForConnected(1500):
            payload = json.dumps({
                "action": "raise",
                "page": start_page,
                "token": os.environ.get("XDG_ACTIVATION_TOKEN", ""),
            }).encode("utf-8")
            sock.write(payload)
            sock.waitForBytesWritten(500)
            sock.disconnectFromServer()
            return 0
        QLocalServer.removeServer(SOCKET_NAME)
        server = QLocalServer()
        server.setSocketOptions(QLocalServer.UserAccessOption)
        server.listen(SOCKET_NAME)

    win = MainWindow(start_page)
    WINDOW["win"] = win
    if server is not None:
        def on_conn():
            while server.hasPendingConnections():
                c = server.nextPendingConnection()
                if not c:
                    continue
                buf = bytearray()

                def _read(conn=c, b=buf):
                    b.extend(bytes(conn.readAll()))

                def _done(conn=c, b=buf):
                    b.extend(bytes(conn.readAll()))
                    for sig in (conn.readyRead, conn.disconnected):
                        try:
                            sig.disconnect()
                        except RuntimeError:
                            pass
                    if b and WINDOW["win"] is not None:
                        WINDOW["win"].handle_message(bytes(b))
                    conn.deleteLater()

                c.readyRead.connect(_read)
                c.disconnected.connect(_done)

        server.newConnection.connect(on_conn)
    win.show()
    if shot_dir:
        only = args.only.split(",") if args.only else None
        screenshot_all(WINDOW, app, shot_dir, only)
    code = app.exec()
    if server is not None:
        server.close()
    from tm.common import shutdown_tasks
    shutdown_tasks()
    return code


if __name__ == "__main__":
    sys.exit(main())
