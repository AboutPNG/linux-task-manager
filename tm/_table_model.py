"""Private helper for the Details, Users and App history pages.

KeyedTreeModel: a QAbstractItemModel whose rows are identified by stable keys and updated in place
(rows that stay keep their position, so selection, expansion and scroll position survive refreshes).
Columns are described by `Col` objects that turn a row (any Python object, usually a dict) into
display text, a numeric/text sort value, an icon, a tooltip and an optional heat fraction (Windows
yellow shading).

SortFilterProxy sorts by SORT_ROLE (numbers stay numbers) and filters with a Python predicate.
"""
import os

from PySide6.QtCore import QAbstractItemModel, QModelIndex, QSortFilterProxyModel, Qt
from PySide6.QtGui import QColor, QFont

from .common import heat_color, is_dark

SORT_ROLE = Qt.UserRole + 1
NODE_ROLE = Qt.UserRole + 2
_BLACK = QColor(0, 0, 0)

RIGHT = Qt.AlignRight | Qt.AlignVCenter
LEFT = Qt.AlignLeft | Qt.AlignVCenter


class Col:
    """One column.

    text(row) -> str; sort(row) -> number or str (default: text, case-insensitive);
    icon(row) -> QIcon or None; tip(row) -> str or None; heat(row) -> 0..1 or None (cell shading);
    bold(row) -> bool.
    """

    def __init__(self, key, title, text, sort=None, width=90, right=False, icon=None, tip=None,
                 heat=None, bold=None, visible=True, header_tip=None):
        self.key, self.title, self.text, self.sort = key, title, text, sort
        self.width, self.align = width, (RIGHT if right else LEFT)
        self.icon, self.tip, self.heat, self.bold = icon, tip, heat, bold
        self.visible, self.header_tip = visible, header_tip


class Node:
    __slots__ = ("key", "row", "parent", "children", "pos", "index")

    def __init__(self, key, row, parent):
        self.key, self.row, self.parent = key, row, parent
        self.children = []
        self.pos = 0
        self.index = {}  # child key -> Node


class KeyedTreeModel(QAbstractItemModel):
    def __init__(self, columns, parent=None):
        super().__init__(parent)
        self.columns = columns
        self.root = Node(None, None, None)
        self.header_text = {}  # column key -> header text override (e.g. "12%\nCPU")
        self._dark = is_dark()
        self._bold = QFont()
        self._bold.setBold(True)

    # ---- public API
    def set_items(self, items):
        """items: list of (key, row, children) where children is a list of the same shape or None.

        Rows whose key is still present are updated in place; others are removed/appended.
        """
        self._dark = is_dark()
        self._reconcile(self.root, items)

    def node(self, index):
        if not index.isValid():
            return self.root
        return index.internalPointer()

    def row_of(self, index):
        return self.node(index).row if index.isValid() else None

    def index_for_path(self, *keys):
        """Index of the node reached by following child keys from the root (invalid if absent)."""
        node, idx = self.root, QModelIndex()
        for k in keys:
            child = node.index.get(k)
            if child is None:
                return QModelIndex()
            idx = self.createIndex(child.pos, 0, child)
            node = child
        return idx

    def iter_nodes(self, node=None):
        node = node or self.root
        for c in node.children:
            yield c
            yield from self.iter_nodes(c)

    def set_header_text(self, key, text):
        if self.header_text.get(key) == text:
            return
        self.header_text[key] = text
        for i, c in enumerate(self.columns):
            if c.key == key:
                self.headerDataChanged.emit(Qt.Horizontal, i, i)

    def column_index(self, key):
        for i, c in enumerate(self.columns):
            if c.key == key:
                return i
        return -1

    # ---- reconcile
    def _parent_index(self, node):
        if node is self.root:
            return QModelIndex()
        return self.createIndex(node.pos, 0, node)

    @staticmethod
    def _build(key, row, children, parent):
        n = Node(key, row, parent)
        for i, (k, r, ch) in enumerate(children or ()):
            if k in n.index:
                continue
            c = KeyedTreeModel._build(k, r, ch, n)
            c.pos = len(n.children)
            n.children.append(c)
            n.index[k] = c
        return n

    def _reconcile(self, node, items):
        new = {}
        for k, r, ch in items:
            if k not in new:
                new[k] = (r, ch)
        pidx = self._parent_index(node)
        # 1. remove vanished rows, in contiguous ranges from the end
        gone = [i for i, c in enumerate(node.children) if c.key not in new]
        if gone:
            ranges, start, prev = [], gone[0], gone[0]
            for i in gone[1:]:
                if i == prev + 1:
                    prev = i
                    continue
                ranges.append((start, prev))
                start = prev = i
            ranges.append((start, prev))
            for a, b in reversed(ranges):
                self.beginRemoveRows(pidx, a, b)
                for c in node.children[a:b + 1]:
                    node.index.pop(c.key, None)
                del node.children[a:b + 1]
                for i in range(a, len(node.children)):
                    node.children[i].pos = i
                self.endRemoveRows()
        # 2. update rows that stay
        changed = []
        for c in node.children:
            r, ch = new[c.key]
            if c.row is not r and c.row != r:
                c.row = r
                changed.append(c.pos)
            if ch is not None or c.children:
                self._reconcile(c, ch or [])
        if changed:
            ncol = len(self.columns) - 1
            start = prev = changed[0]
            for i in changed[1:] + [None]:
                if i is not None and i == prev + 1:
                    prev = i
                    continue
                self.dataChanged.emit(self.createIndex(start, 0, node.children[start]),
                                      self.createIndex(prev, ncol, node.children[prev]))
                if i is not None:
                    start = prev = i
        # 3. append new rows
        added = [k for k in new if k not in node.index]
        if added:
            first = len(node.children)
            self.beginInsertRows(pidx, first, first + len(added) - 1)
            for k in added:
                r, ch = new[k]
                c = self._build(k, r, ch, node)
                c.pos = len(node.children)
                node.children.append(c)
                node.index[k] = c
            self.endInsertRows()

    # ---- QAbstractItemModel
    def index(self, row, column, parent=QModelIndex()):
        pnode = self.node(parent)
        if parent.isValid() and parent.column() != 0:
            return QModelIndex()
        if 0 <= row < len(pnode.children) and 0 <= column < len(self.columns):
            return self.createIndex(row, column, pnode.children[row])
        return QModelIndex()

    def parent(self, index):  # noqa: A003 - Qt API
        if not index.isValid():
            return QModelIndex()
        p = index.internalPointer().parent
        if p is None or p is self.root:
            return QModelIndex()
        return self.createIndex(p.pos, 0, p)

    def rowCount(self, parent=QModelIndex()):
        if parent.isValid() and parent.column() != 0:
            return 0
        return len(self.node(parent).children)

    def columnCount(self, parent=QModelIndex()):
        return len(self.columns)

    def hasChildren(self, parent=QModelIndex()):
        return self.rowCount(parent) > 0

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation != Qt.Horizontal or not 0 <= section < len(self.columns):
            return None
        c = self.columns[section]
        if role == Qt.DisplayRole:
            return self.header_text.get(c.key, c.title)
        if role == Qt.TextAlignmentRole:
            return int(c.align)
        if role == Qt.ToolTipRole:
            return c.header_tip or c.title
        return None

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        node = index.internalPointer()
        c = self.columns[index.column()]
        row = node.row
        try:
            if role == Qt.DisplayRole:
                return c.text(row)
            if role == SORT_ROLE:
                if c.sort is not None:
                    return c.sort(row)
                return (c.text(row) or "").casefold()
            if role == Qt.TextAlignmentRole:
                return int(c.align)
            if role == Qt.DecorationRole:
                return c.icon(row) if c.icon else None
            if role == Qt.BackgroundRole:
                if c.heat is None:
                    return None
                f = c.heat(row)
                return None if f is None else heat_color(f, self._dark)
            if role == Qt.ForegroundRole:
                if c.heat is not None and c.heat(row) is not None:
                    # keep text readable on the yellow shading
                    return None if self._dark else _BLACK
                return None
            if role == Qt.FontRole:
                return self._bold if c.bold and c.bold(row) else None
            if role == Qt.ToolTipRole:
                return c.tip(row) if c.tip else None
            if role == NODE_ROLE:
                return node.key
        except Exception:  # noqa: BLE001 - a bad value must never break painting
            return None
        return None




class SortFilterProxy(QSortFilterProxyModel):
    """Sorts by SORT_ROLE; filters with predicate(node) -> bool (None = show all)."""

    def __init__(self, source, recursive=False, parent=None):
        super().__init__(parent)
        self.predicate = None
        self.setSourceModel(source)
        self.setSortRole(SORT_ROLE)
        self.setDynamicSortFilter(True)
        self.setSortCaseSensitivity(Qt.CaseInsensitive)
        self.setRecursiveFilteringEnabled(recursive)

    def set_predicate(self, fn):
        self.predicate = fn
        self.invalidateFilter()

    def filterAcceptsRow(self, source_row, source_parent):
        if self.predicate is None:
            return True
        src = self.sourceModel()
        pnode = src.node(source_parent)
        if not 0 <= source_row < len(pnode.children):
            return False
        try:
            return bool(self.predicate(pnode.children[source_row]))
        except Exception:  # noqa: BLE001
            return True

    def node(self, proxy_index):
        return self.sourceModel().node(self.mapToSource(proxy_index))


def k_text(n):
    """Windows Details memory format: 123,456 K."""
    if n is None:
        return ""
    return f"{int(n) // 1024:,} K"


# --------------------------------------------------------------------------- view helpers

GENERIC_ICON = "window"  # plain window, like the generic process icon in Windows


def cached_app_icon(name, fallback=GENERIC_ICON):
    """Cached QIcon lookup (delegates to common.app_icon's bounded shared cache)."""
    from .common import app_icon
    return app_icon(name, (fallback, "application-x-executable"))


def apply_column_defaults(view, model):
    """Initial widths and hidden columns from the Col definitions."""
    h = view.header()
    for i, c in enumerate(model.columns):
        h.resizeSection(i, c.width)
        h.setSectionHidden(i, not c.visible)


def save_header(view, model, name):
    from .common import settings
    s = settings()
    s.setValue(f"{name}/header", view.header().saveState())
    s.setValue(f"{name}/columns", ",".join(c.key for c in model.columns))


def restore_header(view, model, name):
    """Restore the header state saved by save_header (ignored if the column set changed)."""
    from .common import settings
    s = settings()
    keys = s.value(f"{name}/columns", "")
    state = s.value(f"{name}/header")
    if state is None or keys != ",".join(c.key for c in model.columns):
        return False
    try:
        return bool(view.header().restoreState(state))
    except (TypeError, ValueError):
        return False


def select_columns_dialog(view, model, parent=None):
    """Windows 'Select columns' dialog: a checklist of all columns (the first one is always shown)."""
    from PySide6.QtWidgets import (
        QDialog, QDialogButtonBox, QLabel, QListWidget, QListWidgetItem, QVBoxLayout,
    )
    h = view.header()
    dlg = QDialog(parent or view)
    dlg.setWindowTitle("Select columns")
    lay = QVBoxLayout(dlg)
    lay.addWidget(QLabel("Select the columns that will appear in the table."))
    lst = QListWidget()
    for i, c in enumerate(model.columns):
        it = QListWidgetItem(c.title.replace("\n", " "))
        it.setData(Qt.UserRole, i)
        flags = Qt.ItemIsUserCheckable | Qt.ItemIsEnabled
        if i == 0:
            flags = Qt.ItemIsUserCheckable  # Name cannot be hidden
        it.setFlags(flags)
        it.setCheckState(Qt.Checked if not h.isSectionHidden(i) else Qt.Unchecked)
        if c.header_tip:
            it.setToolTip(c.header_tip)
        lst.addItem(it)
    lay.addWidget(lst)
    bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel | QDialogButtonBox.RestoreDefaults)
    bb.accepted.connect(dlg.accept)
    bb.rejected.connect(dlg.reject)

    def defaults():
        for r in range(lst.count()):
            it = lst.item(r)
            it.setCheckState(Qt.Checked if model.columns[it.data(Qt.UserRole)].visible else Qt.Unchecked)
    bb.button(QDialogButtonBox.RestoreDefaults).clicked.connect(defaults)
    lay.addWidget(bb)
    dlg.resize(320, 480)
    if dlg.exec() != QDialog.Accepted:
        return False
    for r in range(lst.count()):
        it = lst.item(r)
        i = it.data(Qt.UserRole)
        show = it.checkState() == Qt.Checked or i == 0
        was_hidden = h.isSectionHidden(i)
        h.setSectionHidden(i, not show)
        if show and was_hidden and h.sectionSize(i) < 30:
            h.resizeSection(i, model.columns[i].width)
    return True


def install_header_menu(view, model, extra=None):
    """Right-click on the header: 'Hide column', 'Select columns...', 'Reset columns'."""
    from PySide6.QtWidgets import QMenu
    h = view.header()
    h.setContextMenuPolicy(Qt.CustomContextMenu)

    def show(pos):
        sec = h.logicalIndexAt(pos)
        m = QMenu(view)
        if sec > 0:
            title = model.columns[sec].title.replace("\n", " ")
            m.addAction(f"Hide \"{title}\"", lambda: h.setSectionHidden(sec, True))
        m.addAction("Select columns…", lambda: select_columns_dialog(view, model))
        m.addAction("Size column to fit", lambda: view.resizeColumnToContents(sec)).setEnabled(sec >= 0)
        m.addSeparator()
        m.addAction("Reset columns", lambda: reset_columns(view, model))
        for text, fn in (extra or []):
            m.addAction(text, fn)
        m.exec(h.mapToGlobal(pos))
    h.customContextMenuRequested.connect(show)


def reset_columns(view, model):
    h = view.header()
    for i in range(len(model.columns)):
        vis = h.visualIndex(i)
        if vis != i:
            h.moveSection(vis, i)
    apply_column_defaults(view, model)
