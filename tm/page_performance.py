"""Performance page: Windows 11-style resource tiles on the left, detail graphs + stats on the right."""
import os
from collections import deque

from PySide6.QtCore import QEvent, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QActionGroup, QColor, QFont, QFontMetrics, QKeySequence, QPainter, QShortcut
from PySide6.QtWidgets import (
    QApplication, QBoxLayout, QFrame, QGridLayout, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMenu,
    QScrollArea, QSizePolicy, QStackedWidget, QStyle, QStyledItemDelegate, QToolButton, QVBoxLayout, QWidget,
)

from . import common
from .common import ACCENT, fmt_bytes, fmt_duration, fmt_ghz, setting, set_setting
from .graphs import (
    CAPACITY, CompositionBar, Graph, GraphPanel, LineMarker, Series, SmallLabel, is_dark_palette, mix,
    muted_color, nice_scale, paint_graph,
)

GB = 2**30


# --------------------------------------------------------------------------- formatting helpers

def fmt_speed(bps):
    """Disk/swap speed like Windows: '0 KB/s', '832 KB/s', '12.5 MB/s'."""
    bps = bps or 0
    if bps < 2**20:
        return f"{bps / 1024:.0f} KB/s"
    if bps < 2**30:
        return f"{bps / 2**20:.1f} MB/s"
    return f"{bps / 2**30:.2f} GB/s"


def fmt_bitrate(bps):
    """Network speed in bits like Windows: '0 Kbps', '832 Kbps', '12.5 Mbps'."""
    bits = (bps or 0) * 8
    if bits < 1e6:
        return f"{bits / 1e3:.0f} Kbps"
    if bits < 1e9:
        return f"{bits / 1e6:.1f} Mbps"
    return f"{bits / 1e9:.2f} Gbps"


def fmt_sr(sent, recv):
    """Tile line 'S: 8 R: 832 Kbps' (both values in the unit of the bigger one)."""
    big = max(sent or 0, recv or 0) * 8
    if big < 1e6:
        div, unit, d = 1e3, "Kbps", 0
    elif big < 1e9:
        div, unit, d = 1e6, "Mbps", 1
    else:
        div, unit, d = 1e9, "Gbps", 2
    return f"S: {(sent or 0) * 8 / div:.{d}f} R: {(recv or 0) * 8 / div:.{d}f} {unit}"


def fmt_gb_pair(used, total):
    return f"{(used or 0) / GB:.1f}/{(total or 0) / GB:.1f} GB"


def fmt_link(mbps):
    if not mbps:
        return "Unknown"
    return f"{mbps / 1000:g} Gbps" if mbps >= 1000 else f"{mbps} Mbps"


def pci_location(bus):
    """'00000000:01:00.0' -> 'PCI bus 1, device 0, function 0' (Windows wording)."""
    try:
        parts = bus.split(":")
        dev, fn = parts[-1].split(".")
        return f"PCI bus {int(parts[-2], 16)}, device {int(dev, 16)}, function {int(fn, 16)}"
    except (AttributeError, ValueError, IndexError):
        return bus or ""


def _num(v, fmt, suffix="", none="Not available"):
    return none if v is None else f"{v:{fmt}}{suffix}"


_PCI_NAMES = {}


def nic_model(ifname):
    """Human-readable adapter model from sysfs + pci.ids ('Realtek RTL8111/8168/... Controller')."""
    if ifname in _PCI_NAMES:
        return _PCI_NAMES[ifname]
    name = ""
    base = f"/sys/class/net/{ifname}/device"
    try:
        with open(base + "/vendor") as f:
            ven = f.read().strip().lower().removeprefix("0x")
        with open(base + "/device") as f:
            dev = f.read().strip().lower().removeprefix("0x")
        for path in ("/usr/share/hwdata/pci.ids", "/usr/share/misc/pci.ids"):
            if not os.path.exists(path):
                continue
            vname = ""
            with open(path, encoding="utf-8", errors="replace") as f:
                for line in f:
                    if not vname:
                        if line.startswith(ven + "  "):
                            vname = line[len(ven):].strip()
                    elif line.startswith("\t\t") or line.startswith("#"):
                        continue
                    elif line.startswith("\t"):
                        if line[1:].startswith(dev + "  "):
                            name = f"{vname.split()[0]} {line[1 + len(dev):].strip()}"
                            break
                    else:
                        break
            break
    except (OSError, IndexError):
        pass
    _PCI_NAMES[ifname] = name
    return name


def swap_devices():
    out = []
    try:
        with open("/proc/swaps") as f:
            for line in f.read().splitlines()[1:]:
                parts = line.split()
                if parts:
                    out.append(os.path.basename(parts[0]) if parts[0].startswith("/dev/") else parts[0])
    except OSError:
        pass
    return out


# --------------------------------------------------------------------------- small widgets

class ElidedLabel(QLabel):
    """QLabel that elides instead of growing the layout (long disk labels / adapter names)."""

    def __init__(self, text="", align=Qt.AlignLeft, parent=None):
        super().__init__(text, parent)
        self._align = align
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(20)

    def setText(self, text):
        super().setText(text)
        self.setToolTip(text)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setPen(self.palette().windowText().color())
        p.setFont(self.font())
        text = self.fontMetrics().elidedText(self.text(), Qt.ElideRight, self.width())
        p.drawText(self.rect(), self._align | Qt.AlignVCenter, text)
        p.end()


class StatsPanel(QWidget):
    """Windows stats area: big values with small captions (left), key/value table (right)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = self.box = QBoxLayout(QBoxLayout.LeftToRight, self)
        lay.setContentsMargins(0, 8, 0, 0)
        self.left, self.right = QGridLayout(), QGridLayout()
        self.left.setHorizontalSpacing(26)
        self.left.setVerticalSpacing(10)
        self.right.setHorizontalSpacing(24)
        self.right.setVerticalSpacing(3)
        lay.addLayout(self.left)
        lay.addSpacing(36)
        lay.addLayout(self.right)
        lay.addStretch(1)
        lay.setSpacing(0)
        self.left.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.right.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.labels, self.order = {}, []
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)

    def big(self, caption, row, col, marker=None, colspan=1):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        cap = QHBoxLayout()
        cap.setSpacing(4)
        if marker:
            cap.addWidget(LineMarker(*marker))
        cap.addWidget(SmallLabel(caption))
        cap.addStretch(1)
        v.addLayout(cap)
        val = QLabel("—")
        f = val.font()
        f.setPointSizeF(f.pointSizeF() * 1.5)
        val.setFont(f)
        val.setTextInteractionFlags(Qt.TextSelectableByMouse)
        v.addWidget(val)
        self.left.addWidget(w, row, col, 1, colspan)
        self.labels[caption] = val
        self.order.append(caption)
        return val

    def kv(self, caption):
        r = self.right.rowCount()
        self.right.addWidget(SmallLabel(caption + ":", 0.95), r, 0)
        val = QLabel("—")
        val.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.right.addWidget(val, r, 1)
        self.labels[caption] = val
        self.order.append(caption)
        return val

    def fit(self, width):
        """Put the key/value table under the big values when there is not enough width."""
        need = self.left.sizeHint().width() + 36 + self.right.sizeHint().width()
        d = QBoxLayout.LeftToRight if width >= need else QBoxLayout.TopToBottom
        if self.box.direction() != d:
            self.box.setDirection(d)
            self.box.itemAt(1).changeSize(36 if d == QBoxLayout.LeftToRight else 0,
                                          12 if d == QBoxLayout.TopToBottom else 0)
            self.box.invalidate()

    def set(self, caption, text, tooltip=None):
        lbl = self.labels.get(caption)
        if lbl is not None and lbl.text() != text:
            lbl.setText(text)
        if lbl is not None and tooltip is not None:
            lbl.setToolTip(tooltip)

    def lines(self):
        return [f"{c}:\t{self.labels[c].text()}" for c in self.order]


# --------------------------------------------------------------------------- detail views

class DetailView(QWidget):
    """Right side for one tile: big title + model, graphs, stats."""

    def __init__(self, page, key, color, title, model=""):
        super().__init__()
        self.page, self.key, self.color = page, key, QColor(color)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 0, 12, 8)
        lay.setSpacing(6)
        head = QHBoxLayout()
        self.title_lbl = ElidedLabel(title)
        f = self.title_lbl.font()
        f.setPointSizeF(f.pointSizeF() * 2.0)
        f.setWeight(QFont.DemiBold)
        self.title_lbl.setFont(f)
        self.title_lbl.setMinimumHeight(self.title_lbl.fontMetrics().height() + 4)
        self.model_lbl = ElidedLabel(model, Qt.AlignRight)
        f = self.model_lbl.font()
        f.setPointSizeF(f.pointSizeF() * 1.25)
        self.model_lbl.setFont(f)
        head.addWidget(self.title_lbl, 3)
        head.addWidget(self.model_lbl, 4)
        lay.addLayout(head)
        self.graphs = QVBoxLayout()
        self.graphs.setSpacing(10)
        lay.addLayout(self.graphs, 1)
        self.stats = StatsPanel()
        lay.addWidget(self.stats)

    def h(self, name):
        return self.page.h(name)

    def fit(self, width):
        m = self.layout().contentsMargins()
        self.stats.fit(width - m.left() - m.right())

    def add_menu_actions(self, menu):
        """Extra actions for the right-click / options menu (CPU graph mode...)."""

    def update_view(self, snap):
        raise NotImplementedError

    def summary(self):
        """-> (series, maximum, top_left, top_right) for the graph summary window."""
        raise NotImplementedError

    def copy_text(self):
        lines = [self.title_lbl.text(), "", "\t" + self.model_lbl.text(), ""]
        lines += ["\t" + s for s in self.stats.lines()]
        return "\n".join(lines) + "\n"


class CpuView(DetailView):
    def __init__(self, page, key, snap):
        st = snap["static"]["cpu"]
        super().__init__(page, key, ACCENT["cpu"], "CPU", st.get("model", "CPU"))
        self.overall = Graph(self.color)
        self.cores = QWidget()
        self.core_grid = QGridLayout(self.cores)
        self.core_grid.setContentsMargins(0, 0, 0, 0)
        self.core_grid.setSpacing(4)
        self.core_graphs = []
        self.body = QStackedWidget()
        self.body.addWidget(self.overall)
        self.body.addWidget(self.cores)
        self.panel = GraphPanel(self.color, "% Utilization", "100%", page.time_label(), "0", body=self.body)
        self.graphs.addWidget(self.panel, 1)
        for w in (self.overall, self.cores):
            w.setContextMenuPolicy(Qt.NoContextMenu)
        self.overall.doubleClicked.connect(page.toggle_summary)

        s = self.stats
        s.big("Utilization", 0, 0)
        s.big("Speed", 0, 1)
        s.big("Processes", 1, 0)
        s.big("Threads", 1, 1)
        s.big("Handles", 1, 2)
        s.big("Up time", 2, 0, colspan=2)
        for k in ("Base speed", "Sockets", "Cores", "Logical processors", "Virtualization",
                  "L1 cache", "L2 cache", "L3 cache", "Temperature", "Load average"):
            s.kv(k)
        caches = st.get("caches", {})
        s.set("Base speed", fmt_ghz(st.get("base_mhz")) or "Unknown")
        s.set("Sockets", str(st.get("sockets", 1)))
        s.set("Cores", str(st.get("cores", "")))
        s.set("Logical processors", str(st.get("threads", "")))
        s.set("Virtualization", st.get("virtualization", ""))
        for lvl in ("L1", "L2", "L3"):
            s.set(f"{lvl} cache", fmt_bytes(caches[lvl]) if caches.get(lvl) else "Not available")
        self.set_mode(setting("performance/cpu_graph", "overall"), save=False)

    def set_mode(self, mode, save=True):
        self.mode = "logical" if mode == "logical" else "overall"
        if save:
            set_setting("performance/cpu_graph", self.mode)
        self.body.setCurrentWidget(self.cores if self.mode == "logical" else self.overall)
        if self.page.last:
            self.update_view(self.page.last)

    def _ensure_cores(self, n):
        if len(self.core_graphs) == n:
            return
        for g in self.core_graphs:
            g.setParent(None)
            g.deleteLater()
        self.core_graphs = []
        cols = 1
        while cols * cols < n:
            cols += 1
        for i in range(n):
            g = Graph(self.color, cells=(6, 4), min_size=(30, 20))
            g.setToolTip(f"CPU {i}")
            g.doubleClicked.connect(self.page.toggle_summary)
            self.core_grid.addWidget(g, i // cols, i % cols)
            self.core_graphs.append(g)

    def kernel_series(self):
        dark = is_dark_palette(self.palette())
        c = QColor(self.color).darker(160) if not dark else QColor(self.color).lighter(110)
        return Series(self.h("cpu.sys"), color=c, fill=True, width=1.0, fill_alpha=90 if dark else 70)

    def series(self):
        out = [Series(self.h("cpu"))]
        if self.page.show_kernel:
            out.append(self.kernel_series())
        return out

    def update_view(self, snap):
        cpu, c = snap["cpu"], snap["counts"]
        tick = self.page.tick
        self.panel.set_labels(bottom_left=self.page.time_label())
        if self.mode == "logical":
            n = len(cpu.get("per_core") or [])
            self._ensure_cores(n)
            for i, g in enumerate(self.core_graphs):
                g.set_data([Series(self.h(f"cpu.{i}"))], 100.0, tick)
        else:
            self.overall.set_data(self.series(), 100.0, tick)
        s = self.stats
        s.set("Utilization", f"{cpu['total']:.0f}%",
              f"User {cpu.get('user', 0):.0f}%  ·  Kernel {cpu.get('system', 0):.0f}%  ·  "
              f"I/O wait {cpu.get('iowait', 0):.0f}%")
        s.set("Speed", fmt_ghz(cpu.get("freq_mhz")) or "Unknown")
        s.set("Processes", f"{c['processes']:,}")
        s.set("Threads", f"{c['threads']:,}")
        s.set("Handles", f"{c['handles']:,}")
        s.set("Up time", fmt_duration(snap.get("uptime")))
        s.set("Temperature", _num(cpu.get("temp"), ".0f", " °C"))
        load = cpu.get("load") or (0, 0, 0)
        s.set("Load average", ", ".join(f"{x:.2f}" for x in load))

    def add_menu_actions(self, menu):
        sub = menu.addMenu("Change graph to")
        grp = QActionGroup(sub)
        for mode, text in (("overall", "Overall utilization"), ("logical", "Logical processors")):
            a = sub.addAction(text)
            a.setCheckable(True)
            a.setChecked(self.mode == mode)
            grp.addAction(a)
            a.triggered.connect(lambda _=False, m=mode: self.set_mode(m))
        a = menu.addAction("Show kernel times")
        a.setCheckable(True)
        a.setChecked(self.page.show_kernel)
        a.toggled.connect(self.page.set_show_kernel)

    def summary(self):
        return self.series(), 100.0, "CPU", f"{self.page.last['cpu']['total']:.0f}%" if self.page.last else ""


class MemoryView(DetailView):
    def __init__(self, page, key, snap):
        m = snap["mem"]
        super().__init__(page, key, ACCENT["memory"], "Memory", fmt_bytes(m["total"]))
        self.panel = GraphPanel(self.color, "Memory usage", fmt_bytes(m["total"]), page.time_label(), "0")
        self.panel.graph.doubleClicked.connect(page.toggle_summary)
        self.graphs.addWidget(self.panel, 1)
        self.graphs.addWidget(SmallLabel("Memory composition"))
        self.bar = CompositionBar(self.color)
        self.graphs.addWidget(self.bar)
        s = self.stats
        s.big("In use", 0, 0)
        s.big("Available", 0, 1)
        s.big("Committed", 1, 0)
        s.big("Cached", 1, 1)
        s.big("Buffers", 2, 0)
        s.big("Slab", 2, 1)
        s.big("Shared", 2, 2)
        for k in ("Total", "Free", "Modified", "Standby", "Commit limit"):
            s.kv(k)

    def update_view(self, snap):
        m = snap["mem"]
        total = m["total"]
        self.panel.set_labels(top_right=fmt_bytes(total), bottom_left=self.page.time_label())
        self.panel.graph.set_data([Series(self.h("mem"))], total, self.page.tick)
        used, free, avail = m["used"], m["free"], m["available"]
        modified = max(0, min(m.get("dirty", 0), avail - free))
        standby = max(0, avail - free - modified)
        self.bar.set_segments([("In use", used, 115, False), ("Modified", modified, 70, True),
                               ("Standby", standby, 38, False), ("Free", free, 0, False)], total)
        s = self.stats
        s.set("In use", fmt_bytes(used))
        s.set("Available", fmt_bytes(avail))
        s.set("Committed", fmt_gb_pair(m.get("committed"), m.get("commit_limit")))
        s.set("Cached", fmt_bytes(m.get("cached")))
        s.set("Buffers", fmt_bytes(m.get("buffers")))
        s.set("Slab", fmt_bytes(m.get("slab")))
        s.set("Shared", fmt_bytes(m.get("shared")))
        s.set("Total", fmt_bytes(total))
        s.set("Free", fmt_bytes(free))
        s.set("Modified", fmt_bytes(modified))
        s.set("Standby", fmt_bytes(standby))
        s.set("Commit limit", fmt_bytes(m.get("commit_limit")))

    def summary(self):
        m = self.page.last["mem"]
        return [Series(self.h("mem"))], m["total"], "Memory", fmt_gb_pair(m["used"], m["total"])


class SwapView(DetailView):
    def __init__(self, page, key, snap):
        super().__init__(page, key, ACCENT["swap"], "Swap", ", ".join(swap_devices()))
        self.usage = GraphPanel(self.color, "Swap usage", fmt_bytes(snap["mem"]["swap_total"]),
                                page.time_label(), "0")
        self.usage.graph.doubleClicked.connect(page.toggle_summary)
        self.rate = GraphPanel(self.color, "Swap activity", "", page.time_label(), "0")
        self.graphs.addWidget(self.usage, 3)
        self.graphs.addWidget(self.rate, 2)
        s = self.stats
        s.big("In use", 0, 0)
        s.big("Available", 0, 1)
        s.big("Swap in", 1, 0, marker=(self.color, False))
        s.big("Swap out", 1, 1, marker=(self.color, True))
        for k in ("Total", "Used", "Devices"):
            s.kv(k)

    def update_view(self, snap):
        m = snap["mem"]
        tl = self.page.time_label()
        self.usage.set_labels(top_right=fmt_bytes(m["swap_total"]), bottom_left=tl)
        self.usage.graph.set_data([Series(self.h("swap"))], m["swap_total"] or 1, self.page.tick)
        sin, sout = self.h("swap.in"), self.h("swap.out")
        mx, label = nice_scale(max(list(sin) + list(sout) + [0]))
        self.rate.set_labels(top_right=label, bottom_left=tl)
        self.rate.graph.set_data([Series(sin), Series(sout, dashed=True, fill=False)], mx, self.page.tick)
        s = self.stats
        s.set("In use", fmt_bytes(m["swap_used"]))
        s.set("Available", fmt_bytes(m["swap_free"]))
        s.set("Swap in", fmt_speed(m.get("swap_in_rate")))
        s.set("Swap out", fmt_speed(m.get("swap_out_rate")))
        s.set("Total", fmt_bytes(m["swap_total"]))
        s.set("Used", f"{m.get('swap_percent', 0):.0f}%")
        devs = m.get("swap_devices")
        if devs is None:
            devs = swap_devices()
        s.set("Devices", ", ".join(devs) or "None")
        self.model_lbl.setText(", ".join(devs))

    def summary(self):
        m = self.page.last["mem"]
        return ([Series(self.h("swap"))], m["swap_total"] or 1, "Swap",
                fmt_gb_pair(m["swap_used"], m["swap_total"]))


class DiskView(DetailView):
    def __init__(self, page, key, snap):
        d = page.find_device(snap, key) or {}
        super().__init__(page, key, ACCENT["disk"], d.get("label", "Disk"), d.get("model", ""))
        tl = page.time_label()
        self.active = GraphPanel(self.color, "Active time", "100%", tl, "0")
        self.active.graph.doubleClicked.connect(page.toggle_summary)
        self.rate = GraphPanel(self.color, "Disk transfer rate", "", tl, "0")
        self.graphs.addWidget(self.active, 3)
        self.graphs.addWidget(self.rate, 2)
        s = self.stats
        s.big("Active time", 0, 0)
        s.big("Average response time", 0, 1)
        s.big("Read speed", 1, 0, marker=(self.color, False))
        s.big("Write speed", 1, 1, marker=(self.color, True))
        for k in ("Capacity", "Formatted", "Used", "Free", "System disk", "Page file", "Type", "Mounts"):
            s.kv(k)

    def update_view(self, snap):
        d = self.page.find_device(snap, self.key)
        if not d:
            return
        name = d["name"]
        tl = self.page.time_label()
        self.title_lbl.setText(d["label"])
        self.model_lbl.setText(d.get("model") or name)
        self.active.set_labels(bottom_left=tl)
        self.active.graph.set_data([Series(self.h(f"disk:{name}.active"))], 100.0, self.page.tick)
        rd, wr = self.h(f"disk:{name}.read"), self.h(f"disk:{name}.write")
        mx, label = nice_scale(max(list(rd) + list(wr) + [0]))
        self.rate.set_labels(top_right=label, bottom_left=tl)
        self.rate.graph.set_data([Series(rd), Series(wr, dashed=True, fill=False)], mx, self.page.tick)
        s = self.stats
        s.set("Active time", f"{d['active']:.0f}%")
        s.set("Average response time", f"{d['response_ms']:.1f} ms")
        s.set("Read speed", fmt_speed(d["read_rate"]))
        s.set("Write speed", fmt_speed(d["write_rate"]))
        s.set("Capacity", fmt_bytes(d["capacity"]))
        fmt_total = (d.get("used") or 0) + (d.get("free") or 0)
        s.set("Formatted", fmt_bytes(fmt_total) if fmt_total else "Not mounted")
        s.set("Used", fmt_bytes(d.get("used")) if fmt_total else "—")
        s.set("Free", fmt_bytes(d.get("free")) if fmt_total else "—")
        s.set("System disk", "Yes" if d.get("system_disk") else "No")
        s.set("Page file", "Yes (swap)" if d.get("swap") else "No")
        s.set("Type", d.get("type", ""))
        mounts = d.get("mounts") or []
        txt = ", ".join(mounts[:4]) + (f" (+{len(mounts) - 4} more)" if len(mounts) > 4 else "")
        s.set("Mounts", txt or "None", "\n".join(mounts))

    def summary(self):
        d = self.page.find_device(self.page.last, self.key) or {}
        return ([Series(self.h(f"disk:{d.get('name')}.active"))], 100.0, d.get("label", "Disk"),
                f"{d.get('active', 0):.0f}%")


class NetView(DetailView):
    def __init__(self, page, key, snap):
        n = page.find_device(snap, key) or {}
        super().__init__(page, key, ACCENT["network"], n.get("kind", "Network"),
                         nic_model(n.get("name", "")) or n.get("name", ""))
        self.panel = GraphPanel(self.color, "Throughput", "", page.time_label(), "0")
        self.panel.graph.doubleClicked.connect(page.toggle_summary)
        self.graphs.addWidget(self.panel, 1)
        s = self.stats
        s.big("Send", 0, 0, marker=(self.color, True))
        s.big("Receive", 1, 0, marker=(self.color, False))
        for k in ("Adapter name", "Connection type", "Link speed", "IPv4 address", "IPv6 address",
                  "MAC address", "Total sent", "Total received"):
            s.kv(k)

    def _series(self, n):
        name = n["name"]
        sent, recv = self.h(f"net:{name}.sent"), self.h(f"net:{name}.recv")
        mx, label = nice_scale(max(list(sent) + list(recv) + [0]), "bits")
        return [Series(recv), Series(sent, dashed=True, fill=False)], mx, label

    def update_view(self, snap):
        n = self.page.find_device(snap, self.key)
        if not n:
            return
        series, mx, label = self._series(n)
        self.panel.set_labels(top_right=label, bottom_left=self.page.time_label())
        self.panel.graph.set_data(series, mx, self.page.tick, disabled=not n["up"])
        s = self.stats
        s.set("Send", fmt_bitrate(n["sent_rate"]))
        s.set("Receive", fmt_bitrate(n["recv_rate"]))
        s.set("Adapter name", n["name"])
        s.set("Connection type", n["kind"] + ("" if n["up"] else " (not connected)"))
        s.set("Link speed", fmt_link(n.get("speed_mbps")) if n["up"] else "Not connected")
        v4, v6 = n.get("ipv4") or [], n.get("ipv6") or []
        s.set("IPv4 address", v4[0] if v4 else "None", "\n".join(v4))
        v6g = [a for a in v6 if not a.lower().startswith("fe80")] or v6
        s.set("IPv6 address", v6g[0] if v6g else "None", "\n".join(v6))
        s.set("MAC address", n.get("mac") or "")
        s.set("Total sent", fmt_bytes(n.get("sent_total")))
        s.set("Total received", fmt_bytes(n.get("recv_total")))

    def summary(self):
        n = self.page.find_device(self.page.last, self.key)
        if not n:
            return [], 1, "", ""
        series, mx, label = self._series(n)
        return series, mx, n["kind"], fmt_sr(n["sent_rate"], n["recv_rate"])


class GpuView(DetailView):
    ENGINES = (("util", "Utilization"), ("mem_util", "Memory controller"),
               ("enc_util", "Video encode"), ("dec_util", "Video decode"))

    def __init__(self, page, key, snap):
        g = page.find_device(snap, key) or {}
        super().__init__(page, key, ACCENT["gpu"], f"GPU {g.get('index', 0)}", g.get("name", ""))
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(8)
        self.engine_panels = {}
        for i, (field, text) in enumerate(self.ENGINES):
            p = GraphPanel(self.color, text, "0%", bottom=False)
            p.graph.cells = (10, 6)
            p.graph.doubleClicked.connect(page.toggle_summary)
            grid.addWidget(p, i // 2, i % 2)
            self.engine_panels[field] = p
        self.graphs.addLayout(grid, 3)
        self.mem = GraphPanel(self.color, "Dedicated GPU memory usage", "", page.time_label(), "0")
        self.mem.graph.cells = (10, 4)
        self.graphs.addWidget(self.mem, 1)
        s = self.stats
        s.big("Utilization", 0, 0)
        s.big("Dedicated GPU memory", 0, 1)
        s.big("GPU temperature", 1, 0)
        s.big("Power", 1, 1)
        s.big("Clock", 2, 0)
        s.big("Fan", 2, 1)
        for k in ("Driver version", "Physical location", "Max clock", "Memory clock", "Power limit"):
            s.kv(k)

    def update_view(self, snap):
        g = self.page.find_device(snap, self.key)
        if not g:
            return
        i = g["index"]
        self.title_lbl.setText(f"GPU {i}")
        self.model_lbl.setText(g.get("name", ""))
        for field, p in self.engine_panels.items():
            p.set_labels(top_right=f"{g.get(field) or 0:.0f}%")
            p.graph.set_data([Series(self.h(f"gpu:{i}.{field}"))], 100.0, self.page.tick)
        total = g.get("mem_total") or 1
        self.mem.set_labels(top_right=fmt_bytes(total), bottom_left=self.page.time_label())
        self.mem.graph.set_data([Series(self.h(f"gpu:{i}.mem_used"))], total, self.page.tick)
        s = self.stats
        s.set("Utilization", f"{g.get('util') or 0:.0f}%")
        s.set("Dedicated GPU memory", fmt_gb_pair(g.get("mem_used"), g.get("mem_total")))
        s.set("GPU temperature", _num(g.get("temp"), ".0f", " °C"))
        pw, pl = g.get("power_w"), g.get("power_limit_w")
        s.set("Power", "Not available" if pw is None else
              f"{pw:.0f} W" + (f" / {pl:.0f} W" if pl else ""))
        ck, cmax = g.get("clock_mhz"), g.get("clock_max_mhz")
        s.set("Clock", "Not available" if ck is None else f"{ck:.0f} MHz")
        s.set("Fan", _num(g.get("fan"), ".0f", "%"))
        s.set("Driver version", g.get("driver") or "Unknown")
        s.set("Physical location", pci_location(g.get("pci_bus")))
        s.set("Max clock", _num(cmax, ".0f", " MHz"))
        s.set("Memory clock", _num(g.get("mem_clock_mhz"), ".0f", " MHz"))
        s.set("Power limit", _num(pl, ".0f", " W"))

    def summary(self):
        g = self.page.find_device(self.page.last, self.key) or {}
        i = g.get("index", 0)
        return [Series(self.h(f"gpu:{i}.util"))], 100.0, f"GPU {i}", f"{g.get('util') or 0:.0f}%"


VIEW_CLASSES = {"cpu": CpuView, "mem": MemoryView, "swap": SwapView, "disk": DiskView,
                "net": NetView, "gpu": GpuView}


# --------------------------------------------------------------------------- tiles

class TileDelegate(QStyledItemDelegate):
    """Paints a Windows-style tile: sparkline on the left, title + value lines on the right."""
    HEIGHT = 74

    def __init__(self, page):
        super().__init__(page)
        self.page = page

    def sizeHint(self, option, index):
        return QSize(220, self.HEIGHT)

    def paint(self, p, option, index):
        info = self.page.tile_info.get(index.data(Qt.UserRole))
        if not info:
            return
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        pal = self.page.palette()  # the list's own palette is transparent (style sheet)
        dark = is_dark_palette(pal)
        r = option.rect.adjusted(4, 2, -4, -2)
        win, text = pal.window().color(), pal.windowText().color()
        if option.state & QStyle.State_Selected:
            bg = mix(win, pal.highlight().color(), 0.30 if dark else 0.16)
        elif option.state & QStyle.State_MouseOver:
            bg = mix(win, text, 0.07)
        else:
            bg = None
        if bg is not None:
            p.setPen(Qt.NoPen)
            p.setBrush(bg)
            p.drawRoundedRect(r, 6, 6)
        g = QRect(r.left() + 8, r.center().y() - 24, 72, 48)
        paint_graph(p, g, info["series"], info["color"], info["max"], palette=pal, grid=False,
                    disabled=info.get("disabled", False))
        tx = g.right() + 12
        tw = r.right() - tx - 4
        f = QFont(option.font)
        f.setPointSizeF(f.pointSizeF() * 1.08)
        f.setWeight(QFont.DemiBold)
        sf = QFont(option.font)
        sf.setPointSizeF(sf.pointSizeF() * 0.92)
        tfm, sfm = QFontMetrics(f), QFontMetrics(sf)
        lines = info["lines"]
        total_h = tfm.height() + len(lines) * (sfm.height() + 1)
        y = r.center().y() - total_h // 2
        p.setFont(f)
        p.setPen(text)
        p.drawText(QRect(tx, y, tw, tfm.height()), Qt.AlignLeft | Qt.AlignVCenter,
                   tfm.elidedText(info["title"], Qt.ElideRight, tw))
        y += tfm.height() + 1
        p.setFont(sf)
        p.setPen(muted_color(pal))
        for line in lines:
            p.drawText(QRect(tx, y, tw, sfm.height()), Qt.AlignLeft | Qt.AlignVCenter,
                       sfm.elidedText(line, Qt.ElideRight, tw))
            y += sfm.height() + 1
        p.restore()


class SummaryWindow(QWidget):
    """'Graph summary view': a small always-current window showing only the selected graph."""

    def __init__(self, page):
        super().__init__(page.window(), Qt.Window | Qt.Tool)
        self.page = page
        self.setWindowTitle("Task Manager")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        self.panel = GraphPanel(ACCENT["cpu"], bottom=False)
        self.panel.graph.doubleClicked.connect(self.close)
        self.panel.graph.setToolTip("Double-click to go back")
        lay.addWidget(self.panel)
        self.resize(380, 230)

    def refresh(self, view):
        if view is None or self.page.last is None:
            return
        series, mx, title, value = view.summary()
        self.panel.graph.color = QColor(view.color)
        self.panel.graph.set_data(series, mx, self.page.tick)
        self.panel.set_labels(top_left=title, top_right=value)
        self.setWindowTitle(f"{title} – Task Manager")


# --------------------------------------------------------------------------- page

class Page(QWidget):
    title = "Performance"
    icon_name = "utilities-system-monitor"
    searchable = False

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.hist = {}
        self.tick = 0
        self.last = None
        self._last_time = None
        self.tile_info = {}
        self.tile_keys = []
        self.views = {}
        self.summary_win = None
        self.show_kernel = setting("performance/kernel_times", False, bool)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 4, 8, 4)
        run_btn = common.command_button("Run new task", "system-run", "Run new task (Ctrl+N)",
                                        lambda: ctx.window.run_new_task() if ctx.window else None)
        self.more_btn = QToolButton()
        self.more_btn.setIcon(common.icon("overflow-menu", "view-more-symbolic", "view-more-horizontal-symbolic",
                                          "application-menu"))
        self.more_btn.setAutoRaise(True)
        self.more_btn.setToolTip("More options")
        self.more_btn.setPopupMode(QToolButton.InstantPopup)
        self.more_menu = QMenu(self.more_btn)
        self.more_menu.aboutToShow.connect(lambda: self._fill_menu(self.more_menu))
        self.more_btn.setMenu(self.more_menu)
        self.more_btn.setStyleSheet("QToolButton::menu-indicator { image: none; width: 0; }")
        lay.addWidget(common.page_header("Performance", run_btn, self.more_btn))

        body = QHBoxLayout()
        body.setSpacing(4)
        lay.addLayout(body, 1)
        self.tiles = QListWidget()
        self.tiles.setFrameShape(QListWidget.NoFrame)
        self.tiles.setFixedWidth(262)
        self.tiles.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.tiles.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.tiles.setItemDelegate(TileDelegate(self))
        self.tiles.setMouseTracking(True)
        self.tiles.viewport().setAutoFillBackground(False)
        self.tiles.setStyleSheet("QListWidget { background: transparent; border: none; }")
        self.tiles.currentItemChanged.connect(self._on_tile_changed)
        self.tiles.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tiles.customContextMenuRequested.connect(
            lambda pos: self._show_menu(self.tiles.viewport().mapToGlobal(pos)))
        body.addWidget(self.tiles)
        self.stack = QStackedWidget()
        self.stack.setContextMenuPolicy(Qt.CustomContextMenu)
        self.stack.customContextMenuRequested.connect(
            lambda pos: self._show_menu(self.stack.mapToGlobal(pos)))
        self.placeholder = QLabel("Collecting data…")
        self.placeholder.setAlignment(Qt.AlignCenter)
        self.stack.addWidget(self.placeholder)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.scroll.viewport().setBackgroundRole(self.backgroundRole())
        self.scroll.setWidget(self.stack)
        self.scroll.viewport().installEventFilter(self)
        body.addWidget(self.scroll, 1)

        sc = QShortcut(QKeySequence.Copy, self, self.copy)
        sc.setContext(Qt.WidgetWithChildrenShortcut)

        if ctx.last is not None:
            QTimer.singleShot(0, lambda: self.on_snapshot(ctx.last))

    # ---- layout
    def eventFilter(self, obj, e):
        if obj is self.scroll.viewport() and e.type() == QEvent.Resize:
            self._fit_views()
        return False

    def _fit_views(self):
        w = self.scroll.viewport().width()
        for v in self.views.values():
            v.fit(w)

    def resizeEvent(self, e):
        self.tiles.setFixedWidth(262 if self.width() >= 960 else 214)
        super().resizeEvent(e)

    # ---- history
    def h(self, name):
        d = self.hist.get(name)
        if d is None:
            d = self.hist[name] = deque(maxlen=CAPACITY)
        return d

    def _record(self, snap):
        h = self.h
        cpu, m = snap["cpu"], snap["mem"]
        h("cpu").append(cpu["total"])
        h("cpu.sys").append(cpu.get("system", 0.0))
        for i, v in enumerate(cpu.get("per_core") or []):
            h(f"cpu.{i}").append(v)
        h("mem").append(m["used"])
        h("swap").append(m.get("swap_used", 0))
        h("swap.in").append(m.get("swap_in_rate", 0))
        h("swap.out").append(m.get("swap_out_rate", 0))
        for d in snap.get("disks", []):
            n = d["name"]
            h(f"disk:{n}.active").append(d["active"])
            h(f"disk:{n}.read").append(d["read_rate"])
            h(f"disk:{n}.write").append(d["write_rate"])
        for n in snap.get("nets", []):
            h(f"net:{n['name']}.sent").append(n["sent_rate"])
            h(f"net:{n['name']}.recv").append(n["recv_rate"])
        for g in snap.get("gpus", []):
            i = g["index"]
            for f in ("util", "mem_util", "enc_util", "dec_util", "mem_used"):
                h(f"gpu:{i}.{f}").append(g.get(f) or 0)
        # Prune history deques for unplugged disks / removed network interfaces
        live_disks = {d["name"] for d in snap.get("disks", [])}
        live_nets = {n["name"] for n in snap.get("nets", [])}
        for k in list(self.hist):
            if k.startswith("disk:"):
                dev = k[5:].split(".", 1)[0]
                if dev not in live_disks:
                    self.hist.pop(k, None)
            elif k.startswith("net:"):
                nic = k[4:].split(".", 1)[0]
                if nic not in live_nets:
                    self.hist.pop(k, None)
        self.tick += 1

    def time_label(self):
        ms = getattr(self.ctx.sampler, "interval_ms", 1000) or 1000
        secs = CAPACITY * ms / 1000
        return f"{secs:g} seconds" if secs < 120 else f"{secs / 60:g} minutes"

    # ---- devices / tiles
    @staticmethod
    def find_device(snap, key):
        if not snap or ":" not in key:
            return None
        kind, ident = key.split(":", 1)
        if kind == "disk":
            return next((d for d in snap.get("disks", []) if d["name"] == ident), None)
        if kind == "net":
            return next((n for n in snap.get("nets", []) if n["name"] == ident), None)
        if kind == "gpu":
            return next((g for g in snap.get("gpus", []) if str(g["index"]) == ident), None)
        return None

    def _tiles_for(self, snap):
        h = self.h
        tiles = {}
        cpu, m = snap["cpu"], snap["mem"]
        tiles["cpu"] = {"title": "CPU", "lines": [f"{cpu['total']:.0f}%  {fmt_ghz(cpu.get('freq_mhz'))}"],
                        "color": ACCENT["cpu"], "series": [Series(h("cpu"))], "max": 100.0}
        tiles["mem"] = {"title": "Memory",
                        "lines": [f"{fmt_gb_pair(m['used'], m['total'])} ({m['percent']:.0f}%)"],
                        "color": ACCENT["memory"], "series": [Series(h("mem"))], "max": m["total"]}
        if m.get("swap_total", 0) > 0:
            tiles["swap"] = {"title": "Swap",
                             "lines": [f"{fmt_gb_pair(m['swap_used'], m['swap_total'])} "
                                       f"({m.get('swap_percent', 0):.0f}%)"],
                             "color": ACCENT["swap"], "series": [Series(h("swap"))], "max": m["swap_total"]}
        for d in snap.get("disks", []):
            n = d["name"]
            tiles[f"disk:{n}"] = {"title": d["label"], "lines": [d.get("type", ""), f"{d['active']:.0f}%"],
                                  "color": ACCENT["disk"], "series": [Series(h(f"disk:{n}.active"))],
                                  "max": 100.0}
        for n in snap.get("nets", []):
            name = n["name"]
            sent, recv = h(f"net:{name}.sent"), h(f"net:{name}.recv")
            mx, _ = nice_scale(max(list(sent) + list(recv) + [0]), "bits")
            tiles[f"net:{name}"] = {
                "title": n["kind"], "lines": [name, fmt_sr(n["sent_rate"], n["recv_rate"]) if n["up"]
                                              else "Not connected"],
                "color": ACCENT["network"], "max": mx, "disabled": not n["up"],
                "series": [Series(recv), Series(sent, dashed=True, fill=False)]}
        for g in snap.get("gpus", []):
            i = g["index"]
            temp = g.get("temp")
            val = f"{g.get('util') or 0:.0f}%" + (f" ({temp:.0f} °C)" if temp is not None else "")
            tiles[f"gpu:{i}"] = {"title": f"GPU {i}", "lines": [g.get("name", ""), val],
                                 "color": ACCENT["gpu"], "series": [Series(h(f"gpu:{i}.util"))], "max": 100.0}
        return tiles

    def _rebuild_tiles(self, keys):
        cur = self.current_key() or setting("performance/selected", "cpu") or "cpu"
        self.tiles.blockSignals(True)
        self.tiles.clear()
        for k in keys:
            it = QListWidgetItem()
            it.setData(Qt.UserRole, k)
            it.setSizeHint(QSize(220, TileDelegate.HEIGHT))
            it.setToolTip(self.tile_info[k]["title"])
            self.tiles.addItem(it)
        self.tile_keys = list(keys)
        for gone in [k for k in self.views if k not in keys]:
            v = self.views.pop(gone)
            self.stack.removeWidget(v)
            v.deleteLater()
        self.tiles.blockSignals(False)
        row = keys.index(cur) if cur in keys else 0
        self.tiles.setCurrentRow(row)
        self._on_tile_changed(self.tiles.currentItem(), None)

    def current_key(self):
        it = self.tiles.currentItem()
        return it.data(Qt.UserRole) if it else None

    def current_view(self):
        w = self.stack.currentWidget()
        return w if isinstance(w, DetailView) else None

    def _view_for(self, key):
        v = self.views.get(key)
        if v is None and self.last is not None:
            cls = VIEW_CLASSES.get(key.split(":", 1)[0])
            if cls is None:
                return None
            v = self.views[key] = cls(self, key, self.last)
            self.stack.addWidget(v)
            v.fit(self.scroll.viewport().width())
        return v

    def _on_tile_changed(self, cur, _prev):
        if cur is None:
            return
        key = cur.data(Qt.UserRole)
        if key != setting("performance/selected", None):
            set_setting("performance/selected", key)
        v = self._view_for(key)
        if v is not None:
            self.stack.setCurrentWidget(v)
            if self.last is not None:
                v.update_view(self.last)
                v.fit(self.scroll.viewport().width())
        if self.summary_win is not None and self.summary_win.isVisible():
            self.summary_win.refresh(v)

    def select(self, key):
        """Select a tile by key ('cpu', 'mem', 'swap', 'disk:<dev>', 'net:<if>', 'gpu:<n>')."""
        if key in self.tile_keys:
            self.tiles.setCurrentRow(self.tile_keys.index(key))
            return True
        return False

    # ---- snapshots
    def on_snapshot(self, snap):
        if snap is None:
            return
        if snap.get("time") != self._last_time:  # the window re-sends the last snapshot on page switch
            self._last_time = snap.get("time")
            self.last = snap
            self._record(snap)
        if self.summary_win is not None and self.summary_win.isVisible():
            self.summary_win.refresh(self.current_view())
        win = self.window()
        if not self.isVisible() or (win is not None and win.isMinimized()):
            return
        self.tile_info = self._tiles_for(snap)
        keys = list(self.tile_info)
        if keys != self.tile_keys:
            self._rebuild_tiles(keys)
        self.tiles.viewport().update()
        v = self.current_view()
        if v is not None:
            v.update_view(snap)
            v.fit(self.scroll.viewport().width())

    def on_shown(self):
        if self.last is not None:
            QTimer.singleShot(0, lambda: self.on_snapshot(self.last))

    def shutdown(self):
        if self.summary_win is not None:
            self.summary_win.close()

    # ---- options
    def set_show_kernel(self, on):
        self.show_kernel = bool(on)
        set_setting("performance/kernel_times", self.show_kernel)
        v = self.views.get("cpu")
        if v is not None and self.last is not None:
            v.update_view(self.last)

    def toggle_summary(self):
        if self.summary_win is None:
            self.summary_win = SummaryWindow(self)
        if self.summary_win.isVisible():
            self.summary_win.close()
        else:
            self.summary_win.refresh(self.current_view())
            self.summary_win.show()

    def copy(self):
        v = self.current_view()
        if v is not None:
            QApplication.clipboard().setText(v.copy_text())
            self.ctx.status("Copied to the clipboard", 2500)

    def _fill_menu(self, menu):
        menu.clear()
        v = self.current_view()
        a = menu.addAction("Graph summary view")
        a.setCheckable(True)
        a.setChecked(bool(self.summary_win and self.summary_win.isVisible()))
        a.triggered.connect(self.toggle_summary)
        view_menu = menu.addMenu("View")
        for i, k in enumerate(self.tile_keys):
            info = self.tile_info.get(k, {})
            label = info.get("title", k)
            if k.startswith("net:"):
                label += f" ({k[4:]})"
            act = view_menu.addAction(label)
            act.setCheckable(True)
            act.setChecked(k == self.current_key())
            act.triggered.connect(lambda _=False, row=i: self.tiles.setCurrentRow(row))
        if v is not None:
            if isinstance(v, CpuView):
                menu.addSeparator()
            v.add_menu_actions(menu)
        menu.addSeparator()
        a = menu.addAction(common.icon("edit-copy"), "Copy")
        a.setShortcut(QKeySequence.Copy)
        a.triggered.connect(self.copy)

    def _show_menu(self, global_pos):
        menu = QMenu(self)
        self._fill_menu(menu)
        menu.exec(global_pos)
