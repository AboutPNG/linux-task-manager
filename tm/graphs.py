"""Windows 11 Task Manager-style graph widgets (QPainter, antialiased).

- paint_graph(): the shared painter used by the big graphs and the small tile sparklines.
- Series: one line (values, color, dashed, fill).
- Graph: a QWidget showing one or more series with a scrolling grid.
- GraphPanel: a Graph with the four Windows axis labels around it
  ("% Utilization" ... "100%" above, "60 seconds" ... "0" below).
- CompositionBar: the "Memory composition" bar.
- nice_scale(): autoscale helper ("100 Kbps", "2 MB/s"...).
"""
import math

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QToolTip, QVBoxLayout, QWidget

CAPACITY = 60  # samples shown across a graph (60 seconds at normal update speed)


# --------------------------------------------------------------------------- helpers

def is_dark_palette(pal):
    return pal.window().color().lightness() < 128


def mix(a, b, t):
    """Blend QColor a -> b by t (0..1)."""
    return QColor(int(a.red() + (b.red() - a.red()) * t), int(a.green() + (b.green() - a.green()) * t),
                  int(a.blue() + (b.blue() - a.blue()) * t))


def line_color(color, dark):
    """Accent colors are tuned for light backgrounds; lift them a bit on dark ones."""
    c = QColor(color)
    return c.lighter(140) if dark else c


def muted_color(pal):
    return mix(pal.windowText().color(), pal.window().color(), 0.42)


def nice_scale(peak, unit="bytes", minimum=None):
    """Autoscale like Windows: -> (max value in bytes/s, label like '500 KB/s' or '100 Kbps').

    unit 'bytes' (disk, swap: KB/s, MB/s, GB/s, binary) or 'bits' (network: Kbps, Mbps, Gbps,
    decimal; peak is still given in bytes/s).
    """
    if unit == "bits":
        units = [(1e3, "Kbps"), (1e6, "Mbps"), (1e9, "Gbps")]
        v, mult = (peak or 0) * 8, 1 / 8
        minimum = 100e3 if minimum is None else minimum * 8
    else:
        units = [(1024, "KB/s"), (2**20, "MB/s"), (2**30, "GB/s")]
        v, mult = (peak or 0), 1
        minimum = 100 * 1024 if minimum is None else minimum
    v = max(v, minimum)
    i = 0
    while i < len(units) - 1 and v / units[i][0] >= 1000:
        i += 1
    factor, name = units[i]
    x = v / factor
    e = 10 ** math.floor(math.log10(x)) if x > 0 else 1
    nice = 10 * e
    for m in (1, 2, 5, 10):
        if m * e >= x - 1e-9:
            nice = m * e
            break
    if nice >= 1000 and i < len(units) - 1:
        factor, name = units[i + 1]
        nice = 1
    return nice * factor * mult, f"{nice:g} {name}"


class Series:
    """One line of a graph. values: sequence of numbers (oldest first)."""
    __slots__ = ("values", "color", "dashed", "fill", "width", "fill_alpha")

    def __init__(self, values, color=None, dashed=False, fill=True, width=1.4, fill_alpha=None):
        self.values, self.color, self.dashed, self.fill = values, color, dashed, fill
        self.width, self.fill_alpha = width, fill_alpha


def paint_graph(p, rect, series, color, maximum=100.0, *, palette, scroll=0, capacity=CAPACITY,
                grid=True, cells=(10, 10), disabled=False):
    """Paint a Windows-style graph into rect (QRect/QRectF) with painter p."""
    dark = is_dark_palette(palette)
    accent = QColor("#8a8a8a") if disabled else line_color(color, dark)
    r = QRectF(rect).adjusted(0.5, 0.5, -0.5, -0.5)
    if r.width() < 4 or r.height() < 4:
        return
    p.save()
    p.fillRect(r, palette.base().color())

    # grid (crisp lines, scrolls left one step per sample like Windows)
    if grid:
        p.setRenderHint(QPainter.Antialiasing, False)
        gc = mix(palette.base().color(), accent, 0.24 if dark else 0.17)
        p.setPen(QPen(gc, 1))
        nx, ny = cells
        for i in range(1, ny):
            y = round(r.top() + i * r.height() / ny)
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
        step = r.width() / nx
        per_cell = max(1, capacity // nx)
        off = (scroll % per_cell) / per_cell * step
        x = r.left() + step - off
        while x < r.right() - 1:
            if x > r.left() + 1:
                p.drawLine(QPointF(round(x), r.top()), QPointF(round(x), r.bottom()))
            x += step

    # series
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setClipRect(r)
    maximum = maximum or 1.0
    dx = r.width() / max(1, capacity - 1)
    for s in series:
        vals = list(s.values)[-capacity:]
        if not vals:
            continue
        c = QColor("#8a8a8a") if disabled else line_color(s.color or color, dark)
        n = len(vals)
        pts = QPolygonF()
        for i, v in enumerate(vals):
            x = r.right() - (n - 1 - i) * dx
            f = max(0.0, min(1.0, (v or 0) / maximum))
            pts.append(QPointF(x, r.bottom() - f * (r.height() - 1)))
        if n == 1:
            pts.append(QPointF(r.right(), pts[0].y()))
            pts[0] = QPointF(r.right() - dx, pts[0].y())
        if s.fill:
            path = QPainterPath()
            path.moveTo(pts[0].x(), r.bottom())
            for pt in pts:
                path.lineTo(pt)
            path.lineTo(pts[pts.size() - 1].x(), r.bottom())
            path.closeSubpath()
            fc = QColor(c)
            fc.setAlpha(s.fill_alpha if s.fill_alpha is not None else (70 if dark else 40))
            p.fillPath(path, fc)
        pen = QPen(c, s.width)
        if s.dashed:
            pen.setStyle(Qt.CustomDashLine)
            pen.setDashPattern([3, 2])
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        p.drawPolyline(pts)
    p.setClipping(False)

    # border
    p.setRenderHint(QPainter.Antialiasing, False)
    p.setPen(QPen(accent, 1))
    p.setBrush(Qt.NoBrush)
    p.drawRect(r)
    p.restore()


# --------------------------------------------------------------------------- widgets

class Graph(QWidget):
    """A history graph. Call set_data([Series...], maximum, scroll) to update."""
    doubleClicked = Signal()

    def __init__(self, color, maximum=100.0, grid=True, cells=(10, 10), min_size=(60, 40), parent=None):
        super().__init__(parent)
        self.color, self.maximum, self.grid, self.cells = QColor(color), maximum, grid, cells
        self.series, self.scroll, self.disabled = [], 0, False
        self.setMinimumSize(*min_size)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setAttribute(Qt.WA_OpaquePaintEvent, False)

    def sizeHint(self):
        return QSize(400, 200)

    def set_data(self, series, maximum=None, scroll=None, disabled=False):
        self.series = series
        if maximum is not None:
            self.maximum = maximum
        if scroll is not None:
            self.scroll = scroll
        self.disabled = disabled
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        paint_graph(p, self.rect(), self.series, self.color, self.maximum, palette=self.palette(),
                    scroll=self.scroll, grid=self.grid, cells=self.cells, disabled=self.disabled)
        p.end()

    def mouseDoubleClickEvent(self, e):
        self.doubleClicked.emit()
        super().mouseDoubleClickEvent(e)


class SmallLabel(QLabel):
    """Muted caption text (axis labels, stat captions)."""

    def __init__(self, text="", scale=0.9, parent=None):
        super().__init__(text, parent)
        f = self.font()
        f.setPointSizeF(max(6.5, f.pointSizeF() * scale))
        self.setFont(f)
        self.setStyleSheet("color: palette(placeholder-text);")


class GraphPanel(QWidget):
    """Graph with Windows axis labels: top_left/top_right above, bottom_left/bottom_right below.

    `body` defaults to a new Graph(color); pass another widget (e.g. a grid of graphs) to wrap it.
    """

    def __init__(self, color, top_left="", top_right="", bottom_left="", bottom_right="",
                 maximum=100.0, body=None, bottom=True, label_scale=0.9, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        top = QHBoxLayout()
        self.top_left, self.top_right = SmallLabel(top_left, label_scale), SmallLabel(top_right, label_scale)
        top.addWidget(self.top_left)
        top.addStretch(1)
        top.addWidget(self.top_right)
        lay.addLayout(top)
        self.graph = Graph(color, maximum) if body is None else None
        self.body = body if body is not None else self.graph
        lay.addWidget(self.body, 1)
        self.bottom_left = self.bottom_right = None
        if bottom:
            bot = QHBoxLayout()
            self.bottom_left = SmallLabel(bottom_left, label_scale)
            self.bottom_right = SmallLabel(bottom_right, label_scale)
            bot.addWidget(self.bottom_left)
            bot.addStretch(1)
            bot.addWidget(self.bottom_right)
            lay.addLayout(bot)

    def set_labels(self, top_left=None, top_right=None, bottom_left=None, bottom_right=None):
        for lbl, t in ((self.top_left, top_left), (self.top_right, top_right),
                       (self.bottom_left, bottom_left), (self.bottom_right, bottom_right)):
            if lbl is not None and t is not None and lbl.text() != t:
                lbl.setText(t)


class LineMarker(QWidget):
    """A short solid or dashed line sample next to a caption (Windows 'Read speed' / 'Write speed')."""

    def __init__(self, color, dashed=False, parent=None):
        super().__init__(parent)
        self.color, self.dashed = QColor(color), dashed
        self.setFixedSize(18, 10)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        pen = QPen(line_color(self.color, is_dark_palette(self.palette())), 2)
        if self.dashed:
            pen.setStyle(Qt.CustomDashLine)
            pen.setDashPattern([2, 1.5])
        p.setPen(pen)
        y = self.height() / 2
        p.drawLine(QPointF(1, y), QPointF(self.width() - 1, y))
        p.end()


class CompositionBar(QWidget):
    """Windows 'Memory composition' bar: segments [(name, bytes, alpha 0..255 or None, hatched)]."""

    def __init__(self, color, parent=None):
        super().__init__(parent)
        self.color = QColor(color)
        self.segments, self.total = [], 1
        self.setMinimumHeight(30)
        self.setMaximumHeight(44)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setMouseTracking(True)
        self._rects = []

    def sizeHint(self):
        return QSize(400, 36)

    def set_segments(self, segments, total):
        self.segments, self.total = segments, max(1, total)
        self.update()

    def paintEvent(self, _e):
        from PySide6.QtGui import QBrush
        p = QPainter(self)
        pal = self.palette()
        dark = is_dark_palette(pal)
        accent = line_color(self.color, dark)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.fillRect(r, pal.base().color())
        x = r.left()
        self._rects = []
        for i, (name, value, alpha, hatched) in enumerate(self.segments):
            w = r.width() * max(0, value) / self.total
            seg = QRectF(x, r.top(), w, r.height())
            if i == len(self.segments) - 1:
                seg.setRight(r.right())
            if alpha:
                c = QColor(accent)
                c.setAlpha(alpha)
                p.fillRect(seg, c)
            if hatched:
                hc = QColor(accent)
                hc.setAlpha(110)
                p.fillRect(seg, QBrush(hc, Qt.BDiagPattern))
            if i > 0 and w >= 0:
                p.setPen(QPen(accent, 1))
                p.drawLine(QPointF(round(seg.left()) + 0.5, r.top()), QPointF(round(seg.left()) + 0.5, r.bottom()))
            self._rects.append((seg, name, value))
            x += w
        p.setPen(QPen(accent, 1))
        p.setBrush(Qt.NoBrush)
        p.drawRect(r)
        p.end()

    def mouseMoveEvent(self, e):
        from .common import fmt_bytes
        for seg, name, value in self._rects:
            if seg.contains(e.position()):
                QToolTip.showText(e.globalPosition().toPoint(), f"{name}: {fmt_bytes(value)}", self)
                return
        QToolTip.hideText()
