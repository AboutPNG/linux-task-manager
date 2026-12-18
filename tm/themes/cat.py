"""Cat theme: cozy cream/caramel colors, a sleeping tabby in the navigation column, a grey kitten
peeking over the top bar, faint paw prints. All art is original (tm/themes/assets/cat/make_art.py).

The user's own pictures/GIFs (themes.user_dir("cat")) replace the sleeping cat when present.
"""
import os

from PySide6.QtCore import QEvent, QObject, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import (
    QColor, QFont, QFontMetrics, QImageReader, QMovie, QPainter, QPainterPath, QPalette, QPen,
    QPixmap,
)
from PySide6.QtWidgets import QLabel, QSizePolicy, QWidget

from . import Theme, animations_enabled, asset_path, user_images

KEY = "cat"

# ---- colors
WINDOW = "#F8EFE3"      # cream / oat
NAV_BG = "#F3E5D1"      # navigation column (matches the sleeping cat GIF's edge color)
TOP_BG = "#F8E6D0"      # top bar (matches the peeking cat GIF's edge color)
BASE = "#FFFCF7"        # warm white tables
ALT_BASE = "#FBF3E8"
TEXT = "#3B2A20"        # dark brown text
TITLE = "#6B3A1C"
BUTTON = "#F6E7D3"
HIGHLIGHT = "#F5AD88"   # soft orange (peachy) selection ...
HIGHLIGHT_TEXT = "#2A1A10"  # ... with dark readable text
DISABLED_TEXT = "#A08B7A"
LINE = "#E6CBAA"        # borders
LINE_SOFT = "#F0E0CC"
CARAMEL = "#C0763C"


def _q(path):
    """Path for a Qt stylesheet url()."""
    return path.replace("\\", "/").replace('"', '\\"')


class CatTheme(Theme):
    key = KEY
    label = "Cats"
    description = "Cozy cream and caramel colors with a sleepy tabby, a peeking kitten and paw prints."

    def icon_theme(self):
        return "breeze"  # icons drawn for light backgrounds (the desktop may use the other set)

    # ------------------------------------------------------------------ app-level look
    def palette(self, system_palette):
        pal = QPalette(system_palette)
        roles = {
            QPalette.Window: WINDOW, QPalette.WindowText: TEXT,
            QPalette.Base: BASE, QPalette.AlternateBase: ALT_BASE, QPalette.Text: TEXT,
            QPalette.Button: BUTTON, QPalette.ButtonText: TEXT,
            QPalette.Highlight: HIGHLIGHT, QPalette.HighlightedText: HIGHLIGHT_TEXT,
            QPalette.ToolTipBase: "#FFF4E4", QPalette.ToolTipText: TEXT,
            QPalette.PlaceholderText: "#9C8573",
            QPalette.Light: "#FFFFFF", QPalette.Midlight: "#EEDCC6", QPalette.Mid: "#D6BC9E",
            QPalette.Dark: "#A9886A", QPalette.Shadow: "#5E4433",
            QPalette.Link: "#B4561F", QPalette.LinkVisited: "#8E4585",
            QPalette.BrightText: "#FFFFFF",
        }
        if hasattr(QPalette, "Accent"):
            roles[QPalette.Accent] = HIGHLIGHT
        for group in (QPalette.Active, QPalette.Inactive):
            for role, color in roles.items():
                pal.setColor(group, role, QColor(color))
        pal.setColor(QPalette.Inactive, QPalette.Highlight, QColor("#F8C4A8"))
        disabled = dict(roles)
        disabled.update({
            QPalette.WindowText: DISABLED_TEXT, QPalette.Text: DISABLED_TEXT,
            QPalette.ButtonText: DISABLED_TEXT, QPalette.Button: "#F3E9DC",
            QPalette.Base: "#FBF6EF", QPalette.Highlight: "#E8D5C2",
            QPalette.HighlightedText: "#7A6556", QPalette.PlaceholderText: "#B8A595",
        })
        for role, color in disabled.items():
            pal.setColor(QPalette.Disabled, role, QColor(color))
        return pal

    def stylesheet(self):
        tile = _q(asset_path(KEY, "paw_tile.png"))
        paw = _q(asset_path(KEY, "paw.png"))
        img = {k: _q(asset_path(KEY, k + ".png")) for k in ("check_off", "check_on", "radio_off", "radio_on")}
        return f"""
#topBar {{ background: {TOP_BG}; border-bottom: 1px solid {LINE}; }}
#appTitle {{ color: {TITLE}; font-weight: 600; }}
#topBar QLineEdit {{ background: {BASE}; border: 1px solid #E2C4A2; border-radius: 15px;
    padding: 4px 8px; color: {TEXT}; }}
#topBar QLineEdit:focus {{ border: 1px solid {CARAMEL}; }}
#topBar QLineEdit:disabled {{ background: #F9F1E7; border-color: #EBDCC9; color: {DISABLED_TEXT}; }}
#navColumn {{ background-color: {NAV_BG}; background-image: url("{tile}");
    border-right: 1px solid #EAD7BF; }}
#navRail {{ background-color: {NAV_BG}; background-image: url("{tile}"); border: none; padding: 4px 6px; }}
#navRail::item {{ border-radius: 17px; padding: 6px 10px; color: {TEXT}; }}
#navRail::item:selected {{ background-color: #F6C79D; color: {HIGHLIGHT_TEXT};
    background-image: url("{paw}"); background-position: right center; background-repeat: no-repeat;
    background-origin: content; }}
#navRail::item:hover:!selected {{ background: rgba(214, 132, 70, 0.15); }}
#navFooter {{ background: transparent; }}
#pageTitle {{ color: #5A321A; }}
QHeaderView::section {{ background: #FBF1E4; color: {TEXT}; border: none;
    border-right: 1px solid {LINE_SOFT}; border-bottom: 1px solid {LINE}; padding: 4px 6px; }}
QPushButton {{ background: #FFF7EC; color: {TEXT}; border: 1px solid #DDBE9C; border-radius: 9px;
    padding: 5px 14px; min-width: 56px; }}
QPushButton:hover {{ background: #FDE9D3; border-color: #D9A06E; }}
QPushButton:pressed {{ background: #F7D3AE; }}
QPushButton:default {{ border-color: {CARAMEL}; }}
QPushButton:disabled {{ background: #F4ECE2; color: {DISABLED_TEXT}; border-color: #E9DCCB; }}
QMenu {{ background-color: {BASE}; border: 1px solid #DDBE9C; padding: 4px; }}
QMenu::item {{ background-color: transparent; color: {TEXT}; padding: 5px 26px 5px 8px;
    margin: 1px 2px; border-radius: 6px; }}
QMenu::item:selected {{ background-color: #F7CFA8; color: {HIGHLIGHT_TEXT}; }}
QMenu::item:disabled {{ color: {DISABLED_TEXT}; background-color: transparent; }}
QMenu::separator {{ height: 1px; background: #EAD7BF; margin: 4px 10px; }}
QMenu::icon {{ padding-left: 6px; }}
QMenu::icon:checked {{ background: #F6C79D; border: 1px solid {CARAMEL}; border-radius: 4px; }}
QMenu::indicator {{ width: 16px; height: 16px; padding-left: 6px; }}
QMenu::indicator:non-exclusive:unchecked {{ image: url("{img['check_off']}"); }}
QMenu::indicator:non-exclusive:checked {{ image: url("{img['check_on']}"); }}
QMenu::indicator:exclusive:unchecked {{ image: url("{img['radio_off']}"); }}
QMenu::indicator:exclusive:checked {{ image: url("{img['radio_on']}"); }}
QToolTip {{ background: #FFF4E4; color: {TEXT}; border: 1px solid #DDBE9C; padding: 3px; }}
QStatusBar {{ background: {NAV_BG}; border-top: 1px solid #EAD7BF; color: {TEXT}; }}
"""

    def accents(self):
        return {
            "cpu": "#D9772B",      # orange tabby
            "memory": "#8E4585",   # plum
            "swap": "#B06AA6",     # light plum
            "disk": "#5E8F4E",     # sage green
            "network": "#3E8FCC",  # sky blue
            "gpu": "#1F9A94",      # teal
        }

    def heat_ramp(self):
        return {
            "light": ((0xFD, 0xF0, 0xD8), (0xEE, 0xB0, 0x62)),  # cream -> honey caramel
            "dark": ((0x4A, 0x38, 0x2A), (0x9A, 0x5A, 0x2A)),
        }

    def status_colors(self):
        return {"good": "#4E8A3E", "busy": "#C26E12", "bad": "#C2412D", "off": "#958272"}

    # ------------------------------------------------------------------ window art
    def decorate(self, window):
        art = _CatArt(window)
        for part in (art.build_top_bar, art.build_footer):
            try:
                part()
            except Exception:  # noqa: BLE001 - one broken piece must not take the rest down
                import traceback
                traceback.print_exc()
        art.sync()


# ---------------------------------------------------------------------- helpers

def _scaled_asset(name, dpr):
    """'cat_sleep.gif' -> the @2x file on HiDPI screens (if it exists)."""
    if dpr > 1.2:
        base, ext = os.path.splitext(name)
        p = asset_path(KEY, f"{base}@2x{ext}")
        if os.path.exists(p):
            return p
    return asset_path(KEY, name)


class _CatSpot(QWidget):
    """Space after the app title: draws '=^.^=' and reserves room for the peeking kitten.

    Shrinks to nothing when the window is narrow (minimum size 0), so it never makes the
    window wider than before.
    """

    FACE = "=^.^="

    def __init__(self, cat_w, parent=None):
        super().__init__(parent)
        self.cat_w = cat_w
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        self.setMinimumSize(0, 0)

    def text_w(self):
        return QFontMetrics(self.font()).horizontalAdvance(self.FACE) + 4

    def sizeHint(self):
        return QSize(self.text_w() + 10 + self.cat_w + 6, 20)

    def minimumSizeHint(self):
        return QSize(0, 0)

    def cat_fits(self):
        return self.width() >= self.text_w() + 10 + self.cat_w

    def paintEvent(self, _e):
        if self.width() < self.text_w():
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.TextAntialiasing)
        f = QFont(self.font())
        f.setWeight(QFont.DemiBold)
        p.setFont(f)
        p.setPen(QColor(CARAMEL))
        p.drawText(self.rect().adjusted(0, 0, 0, 0), int(Qt.AlignLeft | Qt.AlignVCenter), self.FACE)
        p.end()


class _Photo(QWidget):
    """Shows the user's own picture: scaled to fit, rounded corners, a thin caramel frame."""

    RADIUS = 12

    def __init__(self, box, parent=None):
        super().__init__(parent)
        self.box = box  # QSize: the most room the picture may take (logical pixels)
        self.pix = None
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFixedSize(box.width() + 16, box.height() + 12)

    def target_size(self, size):
        """Size (device pixels) a picture of `size` is scaled to."""
        dpr = self.devicePixelRatioF() or 1.0
        box = QSize(int(self.box.width() * dpr), int(self.box.height() * dpr))
        if not size.isValid() or size.isEmpty():
            return box
        return size.scaled(box, Qt.KeepAspectRatio)

    def set_image(self, img):
        if img is None or img.isNull():
            return
        pm = img if isinstance(img, QPixmap) else QPixmap.fromImage(img)
        target = self.target_size(pm.size())
        if pm.size() != target:
            pm = pm.scaled(target, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        pm.setDevicePixelRatio(self.devicePixelRatioF() or 1.0)
        self.pix = pm
        self.update()

    def paintEvent(self, _e):
        if self.pix is None:
            return
        sz = self.pix.deviceIndependentSize()
        rect = QRectF((self.width() - sz.width()) / 2, (self.height() - sz.height()) / 2,
                      sz.width(), sz.height())
        path = QPainterPath()
        path.addRoundedRect(rect, self.RADIUS, self.RADIUS)
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        p.setClipPath(path)
        p.drawPixmap(rect.topLeft(), self.pix)
        p.setClipping(False)
        p.setPen(QPen(QColor("#D9A06E"), 2))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(rect.adjusted(1, 1, -1, -1), self.RADIUS - 1, self.RADIUS - 1)
        p.end()


class _CatArt(QObject):
    """All cat decorations of one window. Movies/timers run only while the window is shown,
    not minimized and the art is visible; with animations off nothing runs at all."""

    FOOTER_H = 120          # sleeping cat height (logical px)
    PHOTO_BOX = QSize(184, 176)
    CYCLE_MS = 20000        # user pictures: next one every 20 s

    def __init__(self, window):
        super().__init__(window)
        self.win = window
        self.animate = animations_enabled()
        self.dpr = window.devicePixelRatioF() or 1.0
        self.movies = []        # (QMovie, widget that must be visible for it to run)
        self.stills = []        # (path, QLabel) first frames shown when animations are off
        self.timers = []        # (QTimer, widget)
        self.handle = None
        self.footer_art = None
        self.photo = None
        self.user_movie = None
        self.user_files = []
        self.user_index = 0
        window.installEventFilter(self)

    # ---- running / pausing
    def active(self):
        w = self.win
        try:
            if not w.isVisible() or w.isMinimized():
                return False
            h = w.windowHandle()
            return h is None or h.isExposed()
        except RuntimeError:
            return False

    def sync(self):
        if not self.animate:
            return
        on = self.active()
        for movie, widget in list(self.movies):
            try:
                run = on and widget.isVisible()
                st = movie.state()
                if run and st == QMovie.NotRunning:
                    movie.start()
                elif run and st == QMovie.Paused:
                    movie.setPaused(False)
                elif not run and st == QMovie.Running:
                    movie.setPaused(True)
            except RuntimeError:  # deleted with the window
                pass
        for timer, widget in list(self.timers):
            try:
                run = on and widget.isVisible()
                if run and not timer.isActive():
                    timer.start()
                elif not run and timer.isActive():
                    timer.stop()
            except RuntimeError:
                pass

    def eventFilter(self, obj, ev):
        t = ev.type()
        try:
            if obj is self.win:
                if t == QEvent.Show and self.handle is None and self.win.windowHandle() is not None:
                    self.handle = self.win.windowHandle()
                    self.handle.installEventFilter(self)
                if t in (QEvent.Show, QEvent.Hide, QEvent.WindowStateChange, QEvent.Close):
                    QTimer.singleShot(0, self, self.sync)
                elif t == getattr(QEvent, "DevicePixelRatioChange", None):
                    QTimer.singleShot(0, self, self.refresh_frames)
            elif obj is self.handle and t == QEvent.Expose:
                QTimer.singleShot(0, self, self.sync)
            elif obj is getattr(self, "spot", None) or obj is getattr(self.win, "top_bar", None):
                if t in (QEvent.Resize, QEvent.Move, QEvent.Show, QEvent.LayoutRequest):
                    self.place_peeker()
            elif obj is getattr(self.win, "nav_column", None) and t in (QEvent.Resize, QEvent.Show):
                self.fit_footer()
        except RuntimeError:
            pass
        return False

    @staticmethod
    def _show_frame(label, pm):
        """Put one frame into `label`, sharp on HiDPI screens (scaled to the label's size)."""
        if pm is None or pm.isNull():
            return
        dpr = label.devicePixelRatioF() or 1.0
        target = QSize(round(label.width() * dpr), round(label.height() * dpr))
        if pm.size() != target:
            pm = pm.scaled(target, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        pm.setDevicePixelRatio(dpr)
        label.setPixmap(pm)

    def _movie(self, path, label):
        """QMovie playing `path` in `label`."""
        movie = QMovie(path, parent=label)
        movie.setCacheMode(QMovie.CacheAll)
        movie.frameChanged.connect(lambda _n, m=movie, lab=label: self._show_frame(lab, m.currentPixmap()))
        movie.jumpToFrame(0)
        self._show_frame(label, movie.currentPixmap())
        self.movies.append((movie, label))
        return movie

    def _still(self, path, label):
        """First frame only (animations off)."""
        self.stills.append((path, label))
        self._show_frame(label, QPixmap(path))

    def refresh_frames(self):
        """Screen scale changed (window moved to another monitor): redraw the art sharply."""
        for movie, label in self.movies:
            if label is not self.photo:
                self._show_frame(label, movie.currentPixmap())
        for path, label in self.stills:
            self._show_frame(label, QPixmap(path))

    # ---- top bar: '=^.^=' after the title + a kitten peeking over the bottom edge
    def build_top_bar(self):
        top = self.win.top_bar
        h = max(24, min(40, top.sizeHint().height() - 1))
        w = h * 2
        self.spot = _CatSpot(w, top)
        self.spot.setFont(self.win.findChild(QLabel, "appTitle").font()
                          if self.win.findChild(QLabel, "appTitle") else top.font())
        self.win.top_bar_art.addWidget(self.spot)
        cat = QLabel(top)
        cat.setObjectName("catPeek")
        cat.setAttribute(Qt.WA_TransparentForMouseEvents)
        cat.setAttribute(Qt.WA_TranslucentBackground)
        cat.setStyleSheet("background: transparent;")
        cat.setFixedSize(w, h)
        cat.setToolTip("")
        path = _scaled_asset("cat_peek.gif", self.dpr)
        if self.animate:
            self._movie(path, cat)
        else:
            self._still(path, cat)
        self.peeker = cat
        self.spot.installEventFilter(self)
        top.installEventFilter(self)
        self.place_peeker()

    def place_peeker(self):
        cat, spot, top = getattr(self, "peeker", None), getattr(self, "spot", None), self.win.top_bar
        if cat is None or spot is None:
            return
        fits = spot.cat_fits() and top.height() >= cat.height()
        x = spot.x() + spot.text_w() + 10
        cat.move(x, top.height() - cat.height())
        if fits != cat.isVisible():
            cat.setVisible(fits)
            QTimer.singleShot(0, self, self.sync)
        if fits:
            cat.raise_()

    # ---- navigation footer: sleeping cat, or the user's own pictures
    def build_footer(self):
        holder = self.win.nav_footer
        self.user_files = [p for p in user_images(KEY) if os.path.isfile(p)]
        if self.user_files:
            self.photo = _Photo(self.PHOTO_BOX, self.win.nav_footer_widget)
            holder.addWidget(self.photo, 0, Qt.AlignHCenter | Qt.AlignBottom)
            self.footer_art = self.photo
            if not self.show_user(0, first=True):
                holder.removeWidget(self.photo)
                self.photo.deleteLater()
                self.photo = None
                self.user_files = []
            elif len(self.user_files) > 1 and self.animate:
                timer = QTimer(self)
                timer.setInterval(self.CYCLE_MS)
                timer.timeout.connect(self.next_user)
                self.timers.append((timer, self.photo))
        if self.photo is None:
            lab = QLabel(self.win.nav_footer_widget)
            lab.setObjectName("catSleep")
            lab.setAttribute(Qt.WA_TransparentForMouseEvents)
            lab.setStyleSheet("background: transparent;")
            lab.setFixedSize(200, self.FOOTER_H)
            lab.setToolTip("")
            path = _scaled_asset("cat_sleep.gif", self.dpr)
            if self.animate:
                self._movie(path, lab)
            else:
                self._still(path, lab)
            holder.addWidget(lab, 0, Qt.AlignHCenter | Qt.AlignBottom)
            self.footer_art = lab
        holder.setContentsMargins(0, 2, 0, 4)
        self.win.nav_column.installEventFilter(self)
        self.fit_footer()

    def fit_footer(self):
        """Hide the footer art when the window is too short for it and the whole navigation."""
        art = self.footer_art
        if art is None:
            return
        nav = self.win.nav
        rows = sum(max(0, nav.sizeHintForRow(i)) + 2 * nav.spacing() for i in range(nav.count()))
        need = rows + 16 + art.height() + 6
        show = self.win.nav_column.height() >= need
        if show != (not art.isHidden()):
            art.setVisible(show)
            QTimer.singleShot(0, self, self.sync)

    def _load_user(self, path):
        """Show one user picture. Returns True if it could be loaded."""
        reader = QImageReader(path)
        reader.setAutoTransform(True)  # phone photos: honor the EXIF rotation
        size = reader.size()
        animated = reader.supportsAnimation() and reader.imageCount() != 1
        if animated and self.animate:
            movie = QMovie(path, parent=self.photo)
            if movie.isValid():
                target = self.photo.target_size(size if size.isValid() else movie.frameRect().size())
                movie.setScaledSize(target)
                movie.setCacheMode(QMovie.CacheNone)
                movie.jumpToFrame(0)
                first = movie.currentImage()
                if not first.isNull():
                    movie.frameChanged.connect(lambda _n, m=movie: self.photo.set_image(m.currentImage()))
                    self.photo.set_image(first)
                    self.user_movie = movie
                    self.movies.append((movie, self.photo))
                    return True
            movie.deleteLater()
        if size.isValid():
            reader.setScaledSize(self.photo.target_size(size))
        img = reader.read()
        if img.isNull():
            return False
        self.photo.set_image(img)
        return True

    def show_user(self, index, first=False):
        if self.user_movie is not None:
            old = self.user_movie
            self.movies = [(m, w) for m, w in self.movies if m is not old]
            old.stop()
            old.deleteLater()
            self.user_movie = None
        n = len(self.user_files)
        for k in range(n):
            i = (index + k) % n
            try:
                ok = self._load_user(self.user_files[i])
            except Exception:  # noqa: BLE001 - a broken file must not break the theme
                ok = False
            if ok:
                self.user_index = i
                if not first:
                    self.sync()
                return True
        return False

    def next_user(self):
        self.show_user(self.user_index + 1)


THEME = CatTheme()
