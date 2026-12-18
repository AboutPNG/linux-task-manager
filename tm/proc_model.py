"""Tree model, header and delegate for the Processes page (Windows 11 Task Manager look).

ProcModel keeps one Node per row and updates it in place every refresh:
  * same rows in the same order -> only dataChanged (selection, expansion and scroll untouched)
  * rows added/removed/reordered -> layoutAboutToBeChanged/layoutChanged with the persistent
    indexes moved to the rows' new places (so the view keeps selection, expansion and current row)
Indexes carry an integer node id (internalId), never a Python object pointer.
"""
import itertools
import os

from PySide6.QtCore import QAbstractItemModel, QModelIndex, QPointF, QRect, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QHeaderView, QStyle, QStyledItemDelegate, QStyleOptionHeader, QTreeView,
)

from .common import STATUS_COLORS, app_icon, fmt_bits, fmt_mem, fmt_rate, find_desktop_entry, heat_color, icon

GENERIC_ICON = ("window", "application-x-executable")
SYSTEM_ICON = ("applications-system", "preferences-system")
KERNEL_ICON = ("preferences-system-linux", "cpu", "preferences-system")


def _desktop_exec_index():
    try:
        from .sampler import _desktop_exec_index as idx
        return idx()
    except Exception:  # noqa: BLE001
        return {}


def resolve_icon(name, fallback=GENERIC_ICON):
    """QIcon for a .desktop Icon= value via the shared bounded cache."""
    return app_icon(name, fallback)


def guess_app_icon(app_key, procs):
    """Icon name for an app whose scope did not resolve to a .desktop Icon= (e.g. '/opt/zen/zen')."""
    cands = [os.path.basename(app_key or "")]
    for p in procs[:3]:
        if p.get("exe"):
            cands.append(p["exe"])
            cands.append(os.path.basename(p["exe"]))
    idx = None
    for c in cands:
        if not c:
            continue
        e = find_desktop_entry(c) if "/" not in c else None
        if e and e.get("icon"):
            return e["icon"]
        if idx is None:
            idx = _desktop_exec_index()
        e = idx.get(c)
        if e and e.get("icon"):
            return e["icon"]
    return ""

# --------------------------------------------------------------------------- columns

# (key, header title, numeric, default width, hidden by default)
COLUMNS = [
    ("name", "Name", False, 250, False),
    ("status", "Status", False, 112, False),
    ("pid", "PID", True, 70, True),
    ("user", "Publisher", False, 110, True),
    ("cpu", "CPU", True, 72, False),
    ("mem", "Memory", True, 92, False),
    ("disk", "Disk", True, 82, False),
    ("net", "Network", True, 82, False),
    ("gpu", "GPU", True, 62, False),
    ("engine", "GPU engine", False, 112, False),
    ("power", "Power usage", False, 104, False),
    ("cmd", "Command line", False, 420, True),
]
COL = {c[0]: i for i, c in enumerate(COLUMNS)}
NUMERIC = {i for i, c in enumerate(COLUMNS) if c[2]}
# columns whose cells get the Windows "heat" shading
HEAT_COLS = {COL["cpu"], COL["mem"], COL["disk"], COL["net"], COL["gpu"], COL["engine"], COL["power"]}

POWER_LEVELS = ["Very low", "Low", "Moderate", "High", "Very high"]

ROLE_TOP = Qt.UserRole + 1     # header: total shown above the column name ("12%")
ROLE_NODE = Qt.UserRole + 2    # the Node object (for the page)

SECTION, APP, PROC = "section", "app", "proc"
SECTION_TITLES = {"app": "Apps", "background": "Background processes", "system": "System processes"}
SECTION_ORDER = ["app", "background", "system"]


def power_score(cpu, gpu):
    """Rough 'how much power does this use' number (Windows derives it from CPU, GPU and disk)."""
    return (cpu or 0.0) + 0.5 * (gpu or 0.0)


def power_level(score):
    if score < 0.3:
        return 0
    if score < 3:
        return 1
    if score < 12:
        return 2
    if score < 30:
        return 3
    return 4


def _heat_curve(x):
    """Small values should already be visible, like Windows (sqrt ramp)."""
    if x <= 0:
        return 0.0
    return min(1.0, x) ** 0.5


# --------------------------------------------------------------------------- nodes

_ids = itertools.count(1)


class Node:
    __slots__ = ("uid", "key", "kind", "parent", "children", "row", "d", "label", "icon_key",
                 "procs", "cache", "group")

    def __init__(self, key, kind):
        self.uid = next(_ids)
        self.key = key
        self.kind = kind
        self.parent = None
        self.children = []
        self.row = 0
        self.d = {}           # PROC dict (proc) or aggregate (app)
        self.label = ""
        self.icon_key = None
        self.procs = []       # app: all processes of the app (for End task), proc: [d]
        self.cache = None     # per-refresh cache of display values
        self.group = None

    def pids(self):
        return [p["pid"] for p in self.procs]


def _aggregate(procs):
    """Sum of an app's processes, shaped like a PROC dict for the columns."""
    agg = {"cpu": 0.0, "mem": 0, "disk_rate": 0.0, "net_rate": 0.0, "gpu": 0.0, "gpu_engine": "",
           "status": "", "username": "", "nice": 0, "pid": None, "cmdline": []}
    top_gpu = -1.0
    users = set()
    for p in procs:
        agg["cpu"] += p.get("cpu") or 0.0
        agg["mem"] += p.get("mem") or 0
        agg["disk_rate"] += p.get("disk_rate") or 0.0
        agg["net_rate"] += p.get("net_rate") or 0.0
        g = p.get("gpu") or 0.0
        agg["gpu"] += g
        if g > top_gpu and p.get("gpu_engine"):
            top_gpu, agg["gpu_engine"] = g, p.get("gpu_engine")
        users.add(p.get("username") or "")
    agg["gpu"] = min(100.0, agg["gpu"])
    agg["username"] = ", ".join(sorted(u for u in users if u))
    if procs and all(p.get("status") == "stopped" for p in procs):
        agg["status"] = "stopped"
    if procs and all((p.get("nice") or 0) >= 19 for p in procs):
        agg["nice"] = 19
    agg["pid"] = min(p["pid"] for p in procs) if procs else 0
    return agg


def status_text(d):
    s = d.get("status")
    if s == "stopped":
        return "Suspended"
    if s == "zombie":
        return "Zombie"
    return ""


# --------------------------------------------------------------------------- model

class ProcModel(QAbstractItemModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.root = Node(("root",), "root")
        self.by_id = {}           # uid -> Node
        self.by_key = {}          # key -> Node
        self.pid_node = {}        # pid -> proc Node currently shown
        self.sort_col = -1
        self.sort_order = Qt.AscendingOrder
        self.grouped = True
        self.dark = False
        self.mem_total = 1
        self.link_bps = 0.0       # bytes/s of the fastest network link (heat scale)
        self.header_top = {}      # column -> "12%"
        self._icons = {}
        self._app_icons = {}
        self._procs = {}
        self._visible = None      # set of pids that pass the filter (None = all)
        self._app_match = set()   # app keys whose name matched the filter
        self._shapes = {}         # key -> child keys, as last shown
        self._shapes_root = []
        self.structure_changed = False  # set on layout changes (the page re-applies row spans)

    # ---- icons (cached: QIcon lookups are not free)
    def _icon(self, key):
        ic = self._icons.get(key)
        if ic is None:
            kind, name = key
            if kind == "app":
                ic = resolve_icon(name)
            elif kind == "exe":
                e = _desktop_exec_index().get(name) or _desktop_exec_index().get(os.path.basename(name))
                ic = resolve_icon(e.get("icon") if e else "")
            else:
                ic = icon(*name) if isinstance(name, tuple) else icon(name)
            if len(self._icons) >= 512:
                self._icons.pop(next(iter(self._icons)))
            self._icons[key] = ic
        return ic

    def _app_icon_name(self, akey, plist):
        name = self._app_icons.get(akey)
        if name is None:
            name = plist[0].get("app_icon") or guess_app_icon(akey, plist)
            if len(self._app_icons) >= 256:
                self._app_icons.pop(next(iter(self._app_icons)))
            self._app_icons[akey] = name
        return name

    # ---- Qt model API
    def columnCount(self, parent=QModelIndex()):
        return len(COLUMNS)

    def rowCount(self, parent=QModelIndex()):
        if parent.isValid():
            if parent.column() != 0:
                return 0
            n = self.by_id.get(parent.internalId())
            return len(n.children) if n else 0
        return len(self.root.children)

    def index(self, row, column, parent=QModelIndex()):
        p = self.by_id.get(parent.internalId()) if parent.isValid() else self.root
        if p is None or row < 0 or row >= len(p.children) or column < 0 or column >= len(COLUMNS):
            return QModelIndex()
        return self.createIndex(row, column, p.children[row].uid)

    def parent(self, index=None):
        if index is None:  # QObject.parent()
            return super().parent()
        if not index.isValid():
            return QModelIndex()
        n = self.by_id.get(index.internalId())
        if n is None or n.parent is None or n.parent is self.root:
            return QModelIndex()
        return self.createIndex(n.parent.row, 0, n.parent.uid)

    def hasChildren(self, parent=QModelIndex()):
        if not parent.isValid():
            return bool(self.root.children)
        if parent.column() != 0:
            return False
        n = self.by_id.get(parent.internalId())
        return bool(n and n.children)

    def node(self, index):
        if not index.isValid():
            return None
        return self.by_id.get(index.internalId())

    def index_of(self, node, column=0):
        if node is None or node is self.root or node.uid not in self.by_id:
            return QModelIndex()
        return self.createIndex(node.row, column, node.uid)

    def flags(self, index):
        n = self.node(index)
        if n is None:
            return Qt.NoItemFlags
        if n.kind == SECTION:
            return Qt.ItemIsEnabled
        return Qt.ItemIsEnabled | Qt.ItemIsSelectable

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation != Qt.Horizontal or section < 0 or section >= len(COLUMNS):
            return None
        key, title, numeric = COLUMNS[section][:3]
        if role == Qt.DisplayRole:
            top = self.header_top.get(section)
            return f"{top}\n{title}" if top else title
        if role == ROLE_TOP:
            return self.header_top.get(section, "")
        if role == Qt.ToolTipRole:
            return {
                "cpu": "Total processor use", "mem": "Memory in use (of all installed memory)",
                "disk": "Busiest disk: share of time it was active",
                "net": "Network use of the fastest connection", "gpu": "Busiest graphics card",
                "power": "Estimated power use (from CPU and GPU use)",
                "user": "The user account that runs the process",
            }.get(key, title)
        if role == Qt.TextAlignmentRole:
            return int((Qt.AlignRight if numeric else Qt.AlignLeft) | Qt.AlignVCenter)
        if role == Qt.InitialSortOrderRole:
            # Windows sorts busy-first on the first click of a resource column
            return Qt.DescendingOrder if (numeric and key != "pid") or key == "power" else Qt.AscendingOrder
        return None

    # ---- display values
    def _values(self, n):
        """(texts per column) for a node, cached until the next refresh."""
        if n.cache is not None:
            return n.cache
        d = n.d
        cpu = d.get("cpu") or 0.0
        gpu = d.get("gpu") or 0.0
        pw = power_level(power_score(cpu, gpu))
        texts = [
            n.label,
            status_text(d),
            str(d["pid"]) if n.kind == PROC else "",
            d.get("username") or "",
            f"{cpu:.1f}%",
            fmt_mem(d.get("mem") or 0),
            fmt_rate(d.get("disk_rate") or 0),
            fmt_bits(d.get("net_rate") or 0),
            f"{gpu:.0f}%",
            d.get("gpu_engine") or "",
            POWER_LEVELS[pw],
            " ".join(d.get("cmdline") or []) if n.kind == PROC else "",
        ]
        net_frac = ((d.get("net_rate") or 0) / self.link_bps) if self.link_bps else 0.0
        fr = {
            COL["cpu"]: cpu / 100.0,
            COL["mem"]: (d.get("mem") or 0) / self.mem_total,
            COL["disk"]: (d.get("disk_rate") or 0) / (100 * 2**20),
            COL["net"]: net_frac,
            COL["gpu"]: gpu / 100.0,
            COL["engine"]: gpu / 100.0,
            COL["power"]: pw / 4.0,
        }
        heat = {c: heat_color(_heat_curve(f), self.dark) for c, f in fr.items()}
        n.cache = (texts, heat)
        return n.cache

    def data(self, index, role=Qt.DisplayRole):
        n = self.by_id.get(index.internalId()) if index.isValid() else None
        if n is None:
            return None
        col = index.column()
        if n.kind == SECTION:
            if col == 0:
                if role == Qt.DisplayRole:
                    return n.label
                if role == Qt.FontRole:
                    f = QFont()
                    f.setBold(True)
                    return f
            return None
        if role == Qt.DisplayRole:
            return self._values(n)[0][col]
        if role == Qt.BackgroundRole:
            if col in HEAT_COLS:
                return self._values(n)[1][col]
            return None
        if role == Qt.TextAlignmentRole:
            return int((Qt.AlignRight if col in NUMERIC else Qt.AlignLeft) | Qt.AlignVCenter)
        if role == Qt.DecorationRole:
            if col == 0:
                return self._icon(n.icon_key)
            if col == COL["status"] and (n.d.get("nice") or 0) >= 19:
                return self._icon(("theme", ("battery-profile-powersave", "speedometer")))
            return None
        if role == Qt.ForegroundRole:
            if col == COL["status"] and n.d.get("status") in ("stopped", "zombie"):
                return QColor(STATUS_COLORS["busy"] if n.d.get("status") == "stopped" else STATUS_COLORS["bad"])
            return None
        if role == Qt.ToolTipRole:
            d = n.d
            if n.kind == APP:
                return f"{n.label}\n{len(n.procs)} process{'es' if len(n.procs) != 1 else ''}"
            if col == COL["status"] and (d.get("nice") or 0) >= 19:
                return "Efficiency mode: this process gets the CPU only when nothing else needs it"
            if col in (0, COL["cmd"]):
                cmd = " ".join(d.get("cmdline") or []) or d.get("exe") or ""
                return f"{d.get('name')} (PID {d.get('pid')})" + (f"\n{cmd}" if cmd else "")
            return None
        if role == ROLE_NODE:
            return n
        return None

    # ---- sorting
    def sort(self, column, order=Qt.AscendingOrder):
        self.sort_col, self.sort_order = column, order
        if self._procs:
            self.rebuild()

    def _sort_key(self, col):
        if col == COL["status"]:
            return lambda n: status_text(n.d)
        if col == COL["pid"]:
            return lambda n: n.d.get("pid") or 0
        if col == COL["user"]:
            return lambda n: (n.d.get("username") or "").lower()
        if col == COL["cpu"]:
            return lambda n: n.d.get("cpu") or 0.0
        if col == COL["mem"]:
            return lambda n: n.d.get("mem") or 0
        if col == COL["disk"]:
            return lambda n: n.d.get("disk_rate") or 0.0
        if col == COL["net"]:
            return lambda n: n.d.get("net_rate") or 0.0
        if col == COL["gpu"]:
            return lambda n: n.d.get("gpu") or 0.0
        if col == COL["engine"]:
            return lambda n: n.d.get("gpu_engine") or ""
        if col == COL["power"]:
            return lambda n: power_score(n.d.get("cpu"), n.d.get("gpu"))
        if col == COL["cmd"]:
            return lambda n: " ".join(n.d.get("cmdline") or []).lower()
        return None

    def _sorted(self, nodes):
        nodes.sort(key=lambda n: (n.label.lower(), n.d.get("pid") or 0))
        if self.sort_col > 0:
            key = self._sort_key(self.sort_col)
            if key:
                nodes.sort(key=key, reverse=self.sort_order == Qt.DescendingOrder)
        elif self.sort_col == 0 and self.sort_order == Qt.DescendingOrder:
            nodes.reverse()
        return nodes

    # ---- refresh
    def set_data(self, snap, filter_text="", show_kernel=False, grouped=True, dark=False):
        """Take a snapshot and update the tree in place."""
        self.dark = dark
        self.grouped = grouped
        self.mem_total = max(1, snap["mem"]["total"])
        speeds = [n["speed_mbps"] for n in snap.get("nets", []) if n.get("up") and n.get("speed_mbps")]
        self.link_bps = (max(speeds) * 1e6 / 8) if speeds else 0.0
        # header totals (Windows shows them above the column names)
        cpu = snap["cpu"]["total"]
        disk = max((d.get("active") or 0 for d in snap.get("disks", [])), default=0)
        net = 0.0
        for nic in snap.get("nets", []):
            if nic.get("up") and nic.get("speed_mbps"):
                bits = ((nic.get("sent_rate") or 0) + (nic.get("recv_rate") or 0)) * 8
                net = max(net, bits / (nic["speed_mbps"] * 1e6) * 100)
        gpu = max((g.get("util") or 0 for g in snap.get("gpus", [])), default=0)
        top = {COL["cpu"]: f"{cpu:.0f}%", COL["mem"]: f"{snap['mem']['percent']:.0f}%",
               COL["disk"]: f"{disk:.0f}%", COL["net"]: f"{min(100, net):.0f}%"}
        if snap.get("gpus"):
            top[COL["gpu"]] = f"{gpu:.0f}%"
        header_changed = top != self.header_top
        self.header_top = top

        procs = snap["procs"]
        if not show_kernel:
            procs = {pid: p for pid, p in procs.items() if not p.get("kernel_thread")}
        self._procs = procs
        ft = (filter_text or "").strip().lower()
        if ft:
            vis, app_match = set(), set()
            for pid, p in procs.items():
                an = (p.get("app_name") or "").lower()
                if an and ft in an:
                    app_match.add(p.get("app_key"))
                    vis.add(pid)
                elif (ft in (p.get("name") or "").lower() or ft == str(pid) or str(pid).startswith(ft)
                      and ft.isdigit() or ft in (p.get("username") or "").lower()
                      or ft in " ".join(p.get("cmdline") or []).lower()):
                    vis.add(pid)
            self._visible, self._app_match = vis, app_match
        else:
            self._visible, self._app_match = None, set()
        self.rebuild()
        if header_changed:
            self.headerDataChanged.emit(Qt.Horizontal, COL["cpu"], COL["gpu"])

    def _get(self, key, kind):
        n = self.by_key.get(key)
        if n is None or n.kind != kind:
            n = Node(key, kind)
        return n

    def rebuild(self):
        """Compute the wanted tree from self._procs and apply it with minimal signalling."""
        procs, vis = self._procs, self._visible
        new_by_key = {}
        # New child lists are staged here and installed by _set_tree() only AFTER
        # layoutAboutToBeChanged: mutating live nodes earlier makes Qt record the selection
        # against rows that already moved (selection then jumps to other rows).
        kids = {}
        groups = {"app": [], "background": [], "system": []}
        apps = {}
        for pid, p in procs.items():
            if vis is not None and pid not in vis:
                continue
            g = p.get("group") or "background"
            if g == "app" and p.get("app_key"):
                apps.setdefault(p["app_key"], []).append(p)
            else:
                groups.setdefault(g, []).append(p)

        def proc_node(p, parent_icon=None):
            key = ("p", p["pid"], p.get("create_time"))
            n = self._get(key, PROC)
            n.d = p
            n.procs = [p]
            n.label = p.get("description") or p.get("name") or str(p["pid"])
            n.group = p.get("group")
            if parent_icon:
                n.icon_key = parent_icon
            elif p.get("kernel_thread"):
                n.icon_key = ("theme", KERNEL_ICON)
            elif p.get("group") == "system":
                n.icon_key = ("theme", SYSTEM_ICON)
            elif p.get("exe"):
                n.icon_key = ("exe", p["exe"])
            else:
                n.icon_key = ("theme", GENERIC_ICON)
            n.cache = None
            kids[key] = []
            new_by_key[key] = n
            return n

        app_nodes = []
        for akey, plist in apps.items():
            key = ("a", akey)
            a = self._get(key, APP)
            all_procs = [q for q in self._procs.values() if q.get("app_key") == akey] \
                if vis is not None else plist
            a.procs = all_procs
            a.d = _aggregate(plist)
            a.group = "app"
            first = plist[0]
            name = first.get("app_name") or akey
            a.label = f"{name} ({len(plist)})" if len(plist) > 1 else name
            icon_name = self._app_icon_name(akey, plist)
            a.icon_key = ("app", icon_name)
            a.cache = None
            ic = a.icon_key if icon_name else None
            kids[key] = self._sorted([proc_node(p, ic) for p in plist])
            new_by_key[key] = a
            app_nodes.append(a)

        top = []
        if self.grouped:
            for g in SECTION_ORDER + [g for g in groups if g not in SECTION_ORDER]:
                items = app_nodes if g == "app" else [proc_node(p) for p in groups.get(g, [])]
                if not items:
                    continue
                key = ("s", g)
                s = self._get(key, SECTION)
                s.label = f"{SECTION_TITLES.get(g, g.title())} ({len(items)})"
                s.group = g
                kids[key] = self._sorted(items)
                s.d = {}
                new_by_key[key] = s
                top.append(s)
        else:
            items = list(app_nodes)
            for g, plist in groups.items():
                items.extend(proc_node(p) for p in plist)
            top = self._sorted(items)

        self._apply(top, new_by_key, kids)

    def _apply(self, top, new_by_key, kids):
        """Install the new tree. Same rows in the same order -> dataChanged only; otherwise a
        layout change that moves the persistent indexes (selection, expansion, current row)."""
        new_shapes = {k: [c.key for c in ch] for k, ch in kids.items() if ch}
        same = (self._shapes_root == [c.key for c in top] and self._shapes == new_shapes
                and self.by_key.keys() == new_by_key.keys())
        if same:
            self._set_tree(top, new_by_key, new_shapes, kids)
            self._emit_data_changed(self.root)
            return
        self.layoutAboutToBeChanged.emit()
        old_pers = self.persistentIndexList()
        old_refs = []
        for pi in old_pers:
            n = self.by_id.get(pi.internalId())
            old_refs.append((n.key if n else None, pi.column()))
        self._set_tree(top, new_by_key, new_shapes, kids)
        new_pers = []
        for key, col in old_refs:
            n = self.by_key.get(key) if key else None
            new_pers.append(self.createIndex(n.row, col, n.uid) if n else QModelIndex())
        self.changePersistentIndexList(old_pers, new_pers)
        self.layoutChanged.emit()
        self.structure_changed = True

    def _set_tree(self, top, new_by_key, shapes, kids):
        for k, n in new_by_key.items():
            n.children = kids.get(k, [])
        self.root.children = top
        by_id, pid_node = {}, {}

        def link(parent, children):
            for i, c in enumerate(children):
                c.parent, c.row = parent, i
                by_id[c.uid] = c
                if c.kind == PROC:
                    pid_node[c.d["pid"]] = c
                if c.children:
                    link(c, c.children)
        link(self.root, top)
        self.by_id, self.by_key, self.pid_node = by_id, new_by_key, pid_node
        self._shapes = shapes
        self._shapes_root = [c.key for c in top]

    def _emit_data_changed(self, parent):
        if not parent.children:
            return
        pidx = QModelIndex() if parent is self.root else self.createIndex(parent.row, 0, parent.uid)
        last = len(parent.children) - 1
        self.dataChanged.emit(self.index(0, 0, pidx), self.index(last, len(COLUMNS) - 1, pidx))
        for c in parent.children:
            if c.children:
                self._emit_data_changed(c)

    # ---- helpers for the page
    def sections(self):
        return [n for n in self.root.children if n.kind == SECTION]


# --------------------------------------------------------------------------- header

class ProcHeader(QHeaderView):
    """Two-line Windows 11 header: the total ('12%') above the column name, sort chevron on top."""

    def __init__(self, parent=None):
        super().__init__(Qt.Horizontal, parent)
        self.setSectionsClickable(True)
        self.setHighlightSections(False)
        self.setSortIndicatorShown(True)
        self.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.setMinimumSectionSize(40)

    def _fonts(self):
        big = QFont(self.font())
        big.setPointSizeF(self.font().pointSizeF() * 1.25)
        return big, self.font()

    def sizeHint(self):
        s = super().sizeHint()
        big, small = self._fonts()
        h = QFontMetrics(big).height() + QFontMetrics(small).height() + 14
        return QSize(s.width(), max(h, s.height()))

    def paintSection(self, painter, rect, logical):
        if not rect.isValid():
            return
        painter.save()
        opt = QStyleOptionHeader()
        self.initStyleOptionForIndex(opt, logical)
        opt.rect = rect
        opt.text = ""
        opt.icon = opt.icon.__class__()
        opt.sortIndicator = QStyleOptionHeader.SortIndicator.None_
        self.style().drawControl(QStyle.CE_Header, opt, painter, self)
        painter.restore()

        model = self.model()
        if model is None:
            return
        key, title, numeric = COLUMNS[logical][:3] if logical < len(COLUMNS) else ("", "", False)
        top = model.headerData(logical, Qt.Horizontal, ROLE_TOP) or ""
        big, small = self._fonts()
        r = rect.adjusted(7, 4, -7, -5)
        align = (Qt.AlignRight if numeric else Qt.AlignLeft)
        painter.save()
        pal = self.palette()
        fg = pal.color(pal.ColorRole.WindowText)
        muted = QColor(fg)
        muted.setAlphaF(0.75)
        fm_small = QFontMetrics(small)
        name_rect = QRect(r.left(), r.bottom() - fm_small.height() + 1, r.width(), fm_small.height())
        painter.setFont(small)
        painter.setPen(muted if top else fg)
        painter.drawText(name_rect, int(align | Qt.AlignVCenter),
                         fm_small.elidedText(title, Qt.ElideRight, name_rect.width()))
        if top:
            fm_big = QFontMetrics(big)
            top_rect = QRect(r.left(), name_rect.top() - fm_big.height(), r.width(), fm_big.height())
            painter.setFont(big)
            painter.setPen(fg)
            painter.drawText(top_rect, int(align | Qt.AlignVCenter), top)
        # Windows 11 sort chevron: small, centred at the top edge
        if self.isSortIndicatorShown() and self.sortIndicatorSection() == logical:
            painter.setRenderHint(QPainter.Antialiasing)
            pen = QPen(muted, 1.2)
            painter.setPen(pen)
            cx, cy = rect.center().x(), rect.top() + 5
            if self.sortIndicatorOrder() == Qt.AscendingOrder:
                pts = [QPointF(cx - 4, cy + 2.5), QPointF(cx, cy - 1.5), QPointF(cx + 4, cy + 2.5)]
            else:
                pts = [QPointF(cx - 4, cy - 1.5), QPointF(cx, cy + 2.5), QPointF(cx + 4, cy - 1.5)]
            painter.drawPolyline(QPolygonF(pts))
        painter.restore()


# --------------------------------------------------------------------------- delegate

class ProcDelegate(QStyledItemDelegate):
    """Taller rows (Windows 11 spacing) and flat heat-shaded cells."""

    ROW_PAD = 8

    def sizeHint(self, option, index):
        s = super().sizeHint(option, index)
        return QSize(s.width(), max(s.height(), option.fontMetrics.height()) + self.ROW_PAD)

    def paint(self, painter, option, index):
        bg = index.data(Qt.BackgroundRole)
        if bg is not None:
            # flat fill of the whole cell (the style would draw rounded/inset backgrounds)
            painter.fillRect(option.rect, bg)
        super().paint(painter, option, index)

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        option.backgroundBrush = Qt.NoBrush  # already painted flat in paint()


# --------------------------------------------------------------------------- view

class ProcView(QTreeView):
    """QTreeView without tree lines (Windows look): only the expand chevron for app rows."""

    def drawBranches(self, painter, rect, index):
        model = self.model()
        if model is None or not model.hasChildren(index):
            return
        n = model.node(index) if hasattr(model, "node") else None
        if n is not None and n.kind == SECTION:
            return
        # Windows 11 chevron: '>' collapsed, 'v' expanded, centred in the last indentation slot
        ind = self.indentation()
        cx = rect.right() - ind / 2 + 1
        cy = rect.center().y() + 0.5
        pal = self.palette()
        col = QColor(pal.color(pal.ColorRole.Text))
        col.setAlphaF(0.8)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(col, 1.3))
        if self.isExpanded(index):
            pts = [QPointF(cx - 4, cy - 2), QPointF(cx, cy + 2), QPointF(cx + 4, cy - 2)]
        else:
            pts = [QPointF(cx - 2, cy - 4), QPointF(cx + 2, cy), QPointF(cx - 2, cy + 4)]
        painter.drawPolyline(QPolygonF(pts))
        painter.restore()
