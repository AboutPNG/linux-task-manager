"""Processes page: Windows 11 Task Manager "Processes" (Apps / Background / System groups)."""
from PySide6.QtCore import QByteArray, QItemSelection, QItemSelectionModel, QModelIndex, Qt
from PySide6.QtGui import QAction, QKeySequence, QShortcut
from PySide6.QtWidgets import QMenu, QToolButton, QTreeView, QVBoxLayout, QWidget

from . import actions
from .common import command_button, is_dark, page_header, set_setting, setting, settings, setup_tree
from .proc_model import APP, COLUMNS, PROC, SECTION, ProcDelegate, ProcHeader, ProcModel, ProcView

HEADER_KEY = "processes/header"
GROUP_KEY = "processes/group_by_type"


class Page(QWidget):
    title = "Processes"
    icon_name = "view-list-tree"
    searchable = True

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.snap = None
        self.filter_text = ""
        self.dirty = False
        self.grouped = setting(GROUP_KEY, True, bool)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 4, 8, 0)
        lay.setSpacing(0)

        self.run_btn = command_button("Run new task", "system-run", "Start a program (Ctrl+N)",
                                      self.run_new_task)
        self.end_btn = command_button("End task", "process-stop", "Close the selected app or process (Del)",
                                      self.end_task)
        self.eff_btn = command_button("Efficiency mode", "battery-profile-powersave",
                                      "Lowest priority: the process uses the CPU only when nothing "
                                      "else needs it", None)
        self.eff_btn.setCheckable(True)
        self.eff_btn.clicked.connect(self.toggle_efficiency)
        self.view_btn = command_button("View", "view-list-details", "Grouping and columns")
        self.view_btn.setPopupMode(QToolButton.InstantPopup)
        self.view_menu = QMenu(self.view_btn)
        self.view_menu.aboutToShow.connect(self._fill_view_menu)
        self.view_btn.setMenu(self.view_menu)
        lay.addWidget(page_header("Processes", self.run_btn, self.end_btn, self.eff_btn, self.view_btn))

        self.model = ProcModel(self)
        self.view = ProcView()
        self.view.setObjectName("processTree")
        self.header = ProcHeader(self.view)
        self.view.setHeader(self.header)
        self.view.setModel(self.model)
        setup_tree(self.view, root_decorated=not self.grouped)
        self.view.setItemDelegate(ProcDelegate(self.view))
        self.view.setExpandsOnDoubleClick(False)
        self.view.setAnimated(False)
        self.view.setIndentation(18)
        self.header.setFirstSectionMovable(False)
        self.header.setSortIndicatorClearable(True)
        self.header.setContextMenuPolicy(Qt.CustomContextMenu)
        self.header.customContextMenuRequested.connect(self._header_menu)
        for i, (_k, _t, _num, width, hidden) in enumerate(COLUMNS):
            self.header.resizeSection(i, width)
            self.header.setSectionHidden(i, hidden)
        state = settings().value(HEADER_KEY)
        restored = False
        if isinstance(state, (QByteArray, bytes)) and state:
            restored = self.header.restoreState(QByteArray(state))
            if self.header.count() != len(COLUMNS):
                restored = False
        self._fitted = restored
        if not restored:
            self.header.setSortIndicator(-1, Qt.AscendingOrder)  # no sort: by name, like Windows
        self.header.setSectionHidden(0, False)
        self.model.sort(self.header.sortIndicatorSection(), self.header.sortIndicatorOrder())
        lay.addWidget(self.view, 1)

        self.view.customContextMenuRequested.connect(self._context_menu)
        self.view.doubleClicked.connect(self._double_clicked)
        self.view.collapsed.connect(self._collapsed)
        self.view.selectionModel().selectionChanged.connect(lambda *_: self._update_buttons())
        # QItemSelectionModel keeps only part of a row selection when rows are added/removed in a
        # layout change, so remember the selected rows by node key and put them back afterwards.
        self._saved_sel = None
        self.model.layoutAboutToBeChanged.connect(self._save_selection)
        self.model.layoutChanged.connect(self._restore_selection)
        sc = QShortcut(QKeySequence(Qt.Key_Delete), self.view)
        sc.setContext(Qt.WidgetWithChildrenShortcut)
        sc.activated.connect(self.end_task)
        self._update_buttons()

    # ------------------------------------------------------------------ contract
    def on_snapshot(self, snap):
        self.snap = snap
        win = self.window()
        if not self.isVisible() or (win is not None and win.isMinimized()):
            self.dirty = True
            return
        self._refresh()

    def on_shown(self):
        # the main window calls on_snapshot(last) right after this; nothing else to do
        self.view.setFocus()

    def set_filter(self, text):
        text = (text or "").strip()
        if text == self.filter_text:
            return
        self.filter_text = text
        if self.snap is not None and self.isVisible():
            self._refresh()
            if text:
                self._expand_matching_apps()
        else:
            self.dirty = True

    def select_pid(self, pid):
        if self.snap is not None:
            self._refresh()
        node = self.model.pid_node.get(pid)
        if node is None:
            proc = (self.snap or {}).get("procs", {}).get(pid)
            if proc is None:
                self.ctx.status(f"Process {pid} is no longer running.")
            elif self.filter_text:
                self.ctx.status(f"{proc['name']} (PID {pid}) is hidden by the search text.")
            else:
                self.ctx.status(f"{proc['name']} (PID {pid}) is a kernel thread; turn on "
                                "\"Show kernel threads\" in Settings to see it.")
            return
        idx = self.model.index_of(node)
        p = idx.parent()
        while p.isValid():
            self.view.expand(p)
            p = p.parent()
        self.view.selectionModel().setCurrentIndex(
            idx, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
        self.view.scrollTo(idx, QTreeView.PositionAtCenter)
        self.view.setFocus()

    def shutdown(self):
        settings().setValue(HEADER_KEY, self.header.saveState())
        set_setting(GROUP_KEY, self.grouped)

    # ------------------------------------------------------------------ refresh
    def _refresh(self):
        if self.snap is None:
            return
        self.dirty = False
        self.model.structure_changed = False
        self.model.set_data(self.snap, self.filter_text,
                            show_kernel=setting("show_kernel_threads", False, bool),
                            grouped=self.grouped, dark=is_dark(self))
        if self.model.structure_changed:
            self._fix_sections()
        if not self._fitted:
            self._fit_name_column()
        self._update_buttons()

    def _fit_name_column(self):
        """First run: give the Name column the room the other columns leave (no h-scrollbar)."""
        avail = (self.view.width() - 2 * self.view.frameWidth()
                 - self.view.verticalScrollBar().sizeHint().width())
        if avail < 400:
            return
        others = sum(self.header.sectionSize(i) for i in range(1, len(COLUMNS))
                     if not self.header.isSectionHidden(i))
        self.header.resizeSection(0, max(220, avail - others - 2))
        self._fitted = True

    def _fix_sections(self):
        """Section rows span all columns and stay expanded."""
        root = QModelIndex()
        for n in self.model.sections():
            if not self.view.isFirstColumnSpanned(n.row, root):
                self.view.setFirstColumnSpanned(n.row, root, True)
            idx = self.model.index_of(n)
            if not self.view.isExpanded(idx):
                self.view.expand(idx)
        if not self.grouped:
            for r in range(self.model.rowCount()):
                if self.view.isFirstColumnSpanned(r, root):
                    self.view.setFirstColumnSpanned(r, root, False)

    def _collapsed(self, idx):
        n = self.model.node(idx)
        if n is not None and n.kind == SECTION:
            self.view.expand(idx)

    def _expand_matching_apps(self):
        """While searching, open app groups so the matching processes are visible."""
        for s in self.model.sections():
            if s.group != "app":
                continue
            for a in s.children:
                # matched by a process inside (not by the app's own name): show that process
                if a.children and a.key[1] not in self.model._app_match:
                    self.view.expand(self.model.index_of(a))

    # ------------------------------------------------------------------ selection
    def _save_selection(self):
        sm = self.view.selectionModel()
        keys = []
        seen = set()
        for i in sm.selectedIndexes():
            n = self.model.node(i)
            if n is not None and n.key not in seen:
                seen.add(n.key)
                keys.append(n.key)
        cur = self.model.node(sm.currentIndex())
        self._saved_sel = (keys, cur.key if cur else None, sm.currentIndex().column())

    def _restore_selection(self):
        if self._saved_sel is None:
            return
        keys, cur_key, cur_col = self._saved_sel
        self._saved_sel = None
        sm = self.view.selectionModel()
        sel = QItemSelection()
        last = self.model.columnCount() - 1
        for k in keys:
            n = self.model.by_key.get(k)
            if n is not None and n.kind != SECTION:
                sel.select(self.model.index_of(n, 0), self.model.index_of(n, last))
        sm.select(sel, QItemSelectionModel.ClearAndSelect)
        cur = self.model.by_key.get(cur_key) if cur_key else None
        if cur is not None:
            sm.setCurrentIndex(self.model.index_of(cur, max(0, cur_col)), QItemSelectionModel.NoUpdate)

    def selected_nodes(self):
        rows = self.view.selectionModel().selectedRows(0)
        nodes = [self.model.node(i) for i in rows]
        return [n for n in nodes if n is not None and n.kind in (APP, PROC)]

    def selected_procs(self):
        """PROC dicts of the selection; an app row counts as all of its processes."""
        out, seen = [], set()
        for n in self.selected_nodes():
            for p in n.procs:
                if p["pid"] not in seen:
                    seen.add(p["pid"])
                    out.append(p)
        return out

    def _update_buttons(self):
        procs = self.selected_procs()
        self.end_btn.setEnabled(bool(procs))
        self.eff_btn.setEnabled(bool(procs))
        self.eff_btn.setChecked(bool(procs) and all((p.get("nice") or 0) >= 19 for p in procs))

    # ------------------------------------------------------------------ commands
    def run_new_task(self):
        win = self.ctx.window
        if win is not None and hasattr(win, "run_new_task"):
            win.run_new_task()

    def end_task(self):
        procs = self.selected_procs()
        if procs:
            actions.end_processes(self.ctx, procs, "end", self)

    def toggle_efficiency(self, checked):
        procs = self.selected_procs()
        if not procs:
            self.eff_btn.setChecked(False)
            return
        if not actions.change_priority(self.ctx, procs, 19 if checked else 0, self):
            self._update_buttons()

    def set_grouped(self, on):
        on = bool(on)
        if on == self.grouped:
            return
        self.grouped = on
        set_setting(GROUP_KEY, on)
        self.view.setRootIsDecorated(not on)
        self._refresh()

    # ------------------------------------------------------------------ menus
    def _columns_menu(self, menu):
        for i, (_k, title, *_rest) in enumerate(COLUMNS):
            if i == 0:
                continue
            a = QAction(title, menu)
            a.setCheckable(True)
            a.setChecked(not self.header.isSectionHidden(i))
            a.toggled.connect(lambda on, i=i: self._show_column(i, on))
            menu.addAction(a)

    def _show_column(self, i, on):
        self.header.setSectionHidden(i, not on)
        if on and self.header.sectionSize(i) < 30:
            self.header.resizeSection(i, COLUMNS[i][3])

    def _fill_view_menu(self):
        m = self.view_menu
        m.clear()
        a = m.addAction("Group by type")
        a.setCheckable(True)
        a.setChecked(self.grouped)
        a.setToolTip("Show Apps, Background processes and System processes separately")
        a.toggled.connect(self.set_grouped)
        m.addSeparator()
        m.addAction("Expand all apps", lambda: self._expand_apps(True))
        m.addAction("Collapse all apps", lambda: self._expand_apps(False))
        m.addSeparator()
        cols = m.addMenu("Columns")
        self._columns_menu(cols)
        m.addAction("Reset columns", self._reset_columns)

    def _reset_columns(self):
        for i, (_k, _t, _num, width, hidden) in enumerate(COLUMNS):
            self.header.moveSection(self.header.visualIndex(i), i)
            self.header.resizeSection(i, width)
            self.header.setSectionHidden(i, hidden)

    def _expand_apps(self, expand):
        for a in self._app_nodes():
            idx = self.model.index_of(a)
            self.view.setExpanded(idx, expand)

    def _app_nodes(self):
        out = []
        for n in self.model.root.children:
            if n.kind == APP:
                out.append(n)
            elif n.kind == SECTION:
                out.extend(c for c in n.children if c.kind == APP)
        return out

    def _header_menu(self, pos):
        m = QMenu(self)
        self._columns_menu(m)
        m.addSeparator()
        a = m.addAction("Group by type")
        a.setCheckable(True)
        a.setChecked(self.grouped)
        a.toggled.connect(self.set_grouped)
        m.exec(self.header.mapToGlobal(pos))

    def _context_menu(self, pos):
        idx = self.view.indexAt(pos)
        node = self.model.node(idx)
        if node is None or node.kind == SECTION:
            return
        sel = self.view.selectionModel()
        if not sel.isRowSelected(idx.row(), idx.parent()):
            sel.setCurrentIndex(idx, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
        procs = self.selected_procs()
        if not procs:
            return
        extra = []
        nodes = self.selected_nodes()
        if len(nodes) == 1 and node.kind == APP:
            app_idx = self.model.index_of(node)
            if self.view.isExpanded(app_idx):
                extra.append(("Collapse", "go-up", lambda: self.view.collapse(self.model.index_of(node))))
            else:
                extra.append(("Expand", "go-down", lambda: self.view.expand(self.model.index_of(node))))
        menu = actions.build_process_menu(self.ctx, procs, parent=self.view, extra=extra)
        menu.exec(self.view.viewport().mapToGlobal(pos))
        self._update_buttons()

    def _double_clicked(self, idx):
        node = self.model.node(idx)
        if node is None:
            return
        if node.kind == APP:
            i0 = self.model.index_of(node)
            self.view.setExpanded(i0, not self.view.isExpanded(i0))
        elif node.kind == PROC:
            actions.PropertiesDialog(node.d, self).exec()
