"""Themes: change the whole look of Task Manager.

A theme is a module tm/themes/<key>.py that defines `THEME = SomeTheme()` where SomeTheme
subclasses `Theme` below. Built-in keys, in menu order: default, dark, cat.

How a theme is applied (see apply() / MainWindow.switch_theme in task_manager.py):
  1. app-level look: Qt style (style_name), QPalette (palette), extra Qt stylesheet (stylesheet),
     graph colors (accents -> common.ACCENT), busy-cell shading (heat_ramp -> common.HEAT_RAMP),
     status colors (status_colors -> common.STATUS_COLORS). Everything is reset to the
     defaults first, so the "default" theme changes nothing.
  2. a brand-new MainWindow is built (pages read colors at construction), then
     theme.decorate(window) may add art/animations to it. Because the window is rebuilt on every
     theme change, decorate() never needs an "undo".

Images and GIFs:
  - shipped art lives in tm/themes/assets/<key>/   (asset_path(key, name))
  - the user's own pictures/GIFs go in ~/.local/share/TaskManager/themes/<key>/
    (user_dir(key), user_images(key)); themes that show art should prefer those when present.
"""
import importlib
import os
import shutil
import traceback

from PySide6.QtGui import QColor, QIcon, QImageReader, QPalette

from .. import common

ORDER = ["default", "dark", "cat"]
CUSTOM_IMAGE_THEMES = ("cat",)
ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
IMAGE_EXTS = (".gif", ".png", ".jpg", ".jpeg", ".webp", ".svg", ".apng")


class Theme:
    key = "default"
    label = "Default"
    description = "Follows your desktop's native Qt theme and colors."

    def style_name(self):
        """Qt style to use (e.g. 'Fusion'), or None to keep the system style (Breeze)."""
        return None

    def icon_theme(self):
        """Freedesktop icon theme to use ('breeze' = dark glyphs for light backgrounds,
        'breeze-dark' = light glyphs for dark backgrounds), or None to keep the system's."""
        return None

    def palette(self, system_palette):
        """Return a QPalette, or None to keep the system palette."""
        return None

    def stylesheet(self):
        """Extra Qt stylesheet appended to the app's base stylesheet."""
        return ""

    def accents(self):
        """Overrides for common.ACCENT: {"cpu"|"memory"|"swap"|"disk"|"network"|"gpu": QColor}."""
        return {}

    def heat_ramp(self):
        """Overrides for common.HEAT_RAMP: {"light"|"dark": ((r,g,b) low, (r,g,b) high)}."""
        return {}

    def status_colors(self):
        """Overrides for common.STATUS_COLORS: {"good"|"busy"|"bad"|"off": "#rrggbb"}."""
        return {}

    def decorate(self, window):
        """Add art/animations to a freshly built MainWindow. Hook points on the window:
        window.top_bar (QWidget, HBox layout), window.top_bar_art (QHBoxLayout inside the top bar,
        before the search box, empty), window.nav (QListWidget nav rail),
        window.nav_footer (QVBoxLayout under the nav rail, empty), window.stack (QStackedWidget of
        pages), window.pages (dict key -> page), window.body (central QWidget, objectName 'body'),
        window.statusBar(). Keep anything you create parented to the window.
        """


# --------------------------------------------------------------------------- registry

_CACHE = {}


def get(key):
    """Theme object for key (falls back to default if the module is missing or broken)."""
    key = key if key in ORDER else "default"
    if key in _CACHE:
        return _CACHE[key]
    th = None
    if key != "default":
        try:
            th = importlib.import_module(f"{__name__}.{key}").THEME
        except Exception:  # noqa: BLE001 - a broken theme must not stop the app
            traceback.print_exc()
            th = None
    if th is None:
        th = Theme()
    _CACHE[key] = th
    return th


def available():
    """[(key, label, description)] for the Settings page."""
    out = []
    for k in ORDER:
        th = get(k)
        if k != "default" and type(th) is Theme:
            continue  # module missing/broken
        out.append((k, th.label, th.description))
    return out


def asset_path(key, name):
    return os.path.join(ASSETS, key, name)


def user_dir(key):
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(base, "TaskManager", "themes", key)


def _is_image_file(path):
    low = path.lower()
    if low.endswith(IMAGE_EXTS):
        return True
    _, ext = os.path.splitext(low)
    if not ext and os.path.isfile(path):
        try:
            return bool(QImageReader.imageFormat(path))
        except Exception:  # noqa: BLE001
            return False
    return False


def user_images(key):
    """The user's own pictures/GIFs for a theme (sorted), [] if none."""
    d = user_dir(key)
    try:
        out = []
        for f in sorted(os.listdir(d)):
            p = os.path.join(d, f)
            if os.path.isfile(p) and _is_image_file(p):
                out.append(p)
        return out
    except OSError:
        return []


def import_user_images(key, paths):
    """Copy image/GIF files into theme `key`'s user picture folder.

    Returns (imported_paths, errors). Validates files with QImageReader and avoids overwriting
    existing files with different names by adding a numeric suffix when needed.
    """
    dst_dir = ensure_user_dir(key)
    dst_real = os.path.realpath(dst_dir)
    imported, errors = [], []
    for src in paths:
        if not src or not os.path.isfile(src):
            errors.append(f"Not found: {src}")
            continue
        fmt = bytes(QImageReader.imageFormat(src)).decode(errors="ignore").lower()
        if not fmt and not src.lower().endswith(".svg"):
            errors.append(f"Unsupported image file: {os.path.basename(src)}")
            continue
        if os.path.realpath(os.path.dirname(src)) == dst_real:
            imported.append(src)
            continue
        name = os.path.basename(src)
        stem, ext = os.path.splitext(name)
        if not ext and fmt:
            ext = "." + ("jpg" if fmt == "jpeg" else fmt)
            name = stem + ext
        dst = os.path.join(dst_dir, name)
        n = 2
        while os.path.exists(dst):
            dst = os.path.join(dst_dir, f"{stem}_{n}{ext}")
            n += 1
        try:
            shutil.copy2(src, dst)
            imported.append(dst)
        except OSError as e:
            errors.append(f"{name}: {e}")
    return imported, errors


def remove_user_image(key, path):
    """Safely delete a user-imported picture belonging to theme `key`. Returns True on success."""
    if not path:
        return False
    dst_real = os.path.realpath(user_dir(key))
    target_real = os.path.realpath(path)
    if not target_real.startswith(dst_real + os.sep):
        return False
    try:
        os.remove(target_real)
        return True
    except OSError:
        return False


def animations_enabled():
    """User option (Settings → Theme → Play theme animations); themes must honor it."""
    return common.setting("theme_animations", True, bool)


def ensure_user_dir(key):
    d = user_dir(key)
    os.makedirs(d, exist_ok=True)
    readme = os.path.join(d, "README.txt")
    if not os.path.exists(readme):
        with open(readme, "w") as f:
            f.write("Put your own pictures or GIFs (.gif .png .jpg .webp .svg) in this folder.\n"
                    f"The '{get(key).label}' theme shows them in Task Manager.\n"
                    "Task Manager picks up new pictures by itself a moment after you add them.\n")
    return d


# --------------------------------------------------------------------------- applying

_DEFAULTS = {}


def init(app):
    """Remember the untouched system look (call once, right after QApplication is created)."""
    if not _DEFAULTS:
        _DEFAULTS["palette"] = QPalette(app.palette())
        _DEFAULTS["style"] = app.style().name() or "Breeze"
        _DEFAULTS["current_style"] = _DEFAULTS["style"]
        _DEFAULTS["icons"] = QIcon.themeName()


def apply(app, key, base_stylesheet=""):
    """Apply the app-level part of theme `key`. Returns the Theme object."""
    init(app)
    th = get(key)
    # reset to the system look first
    # (app.style() is a stylesheet proxy with an empty name once a stylesheet is set, so the
    # active style name is tracked here instead of asked from Qt)
    want_style = th.style_name() or _DEFAULTS["style"]
    if want_style and _DEFAULTS.get("current_style", _DEFAULTS["style"]).lower() != want_style.lower():
        app.setStyle(want_style)
        _DEFAULTS["current_style"] = want_style
    pal = th.palette(QPalette(_DEFAULTS["palette"]))
    if pal is not None:
        app.setPalette(pal)
        _DEFAULTS["palette_changed"] = True
    elif _DEFAULTS.get("palette_changed"):  # back from a themed palette: restore the system one
        app.setPalette(QPalette(_DEFAULTS["palette"]))
        _DEFAULTS["palette_changed"] = False
    icons = th.icon_theme() or _DEFAULTS["icons"]
    if icons and QIcon.themeName() != icons and (
            icons == _DEFAULTS["icons"] or any(os.path.isdir(os.path.join(d, "icons", icons))
                                               for d in common.xdg_data_dirs())):
        QIcon.setThemeName(icons)
        common.clear_icon_cache()
    common.ACCENT.clear()
    common.ACCENT.update(common.DEFAULT_ACCENT)
    common.ACCENT.update({k: QColor(v) for k, v in (th.accents() or {}).items()})
    common.HEAT_RAMP.clear()
    common.HEAT_RAMP.update(common.DEFAULT_HEAT_RAMP)
    common.HEAT_RAMP.update(th.heat_ramp() or {})
    common.STATUS_COLORS.clear()
    common.STATUS_COLORS.update(common.DEFAULT_STATUS_COLORS)
    common.STATUS_COLORS.update(th.status_colors() or {})
    app.setStyleSheet(base_stylesheet + "\n" + (th.stylesheet() or ""))
    return th


def decorate(window, key):
    th = get(key)
    try:
        th.decorate(window)
    except Exception:  # noqa: BLE001 - art must never break the app
        traceback.print_exc()
