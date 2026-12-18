"""Dark theme: Windows 11 Task Manager's dark mode.

Charcoal window (#202020), slightly lighter panels and tables (#2b2b2b), white text, a blue accent
for selection and the selected navigation item, subtle borders, brighter graph colors, dark-gold
busy-cell shading and status colors that read well on a dark background.
"""
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QStyleFactory

from . import Theme, asset_path

# --------------------------------------------------------------------------- colors

WINDOW = "#202020"        # window, navigation rail, top bar, status bar
PANEL = "#2b2b2b"         # tables, text fields, graphs (Base)
PANEL_ALT = "#323232"     # alternate rows, hover
BUTTON = "#2d2d2d"        # push buttons, combo boxes
POPUP = "#2c2c2c"         # tooltips
BORDER = "#3a3a3a"        # subtle 1 px borders
BORDER_STRONG = "#4a4a4a"  # borders of controls (buttons, fields)
TEXT = "#ffffff"
TEXT_MUTED = "#a6a6a6"    # placeholder text, captions
TEXT_DISABLED = "#787878"
SELECTION = "#0f6cbd"     # Windows 11 blue; white text on it has a 5:1 contrast
SELECTION_INACTIVE = "#1d4d7a"
ACCENT_LIGHT = "#60cdff"  # Windows 11 dark-mode accent (nav pill, links)
NAV_HOVER = "#2a2a2a"     # navigation rail: item under the mouse
NAV_SELECTED = "#363636"  # navigation rail: current page (plus the blue pill)

# Graph colors as they should look on screen. graphs.line_color() brightens every accent by 140 %
# on dark palettes, so accents() hands out the matching darker "pre-lift" values (see _pre_lift).
GRAPH = {
    "cpu": "#4ca6ff",      # blue
    "memory": "#bb86f0",   # purple
    "swap": "#d6a6f5",     # light purple
    "disk": "#5ccf6e",     # green
    "network": "#f5a24a",  # orange
    "gpu": "#3ccfcf",      # teal
}


def _pre_lift(hex_color, factor=1.40):
    """Color that becomes hex_color after QColor.lighter(140) (which graphs apply on dark)."""
    c = QColor(hex_color)
    h, s, v, a = c.getHsvF()
    return QColor.fromHsvF(max(h, 0.0), s, min(1.0, v / factor), a)


def _palette(system_palette):
    pal = QPalette()
    R = QPalette.ColorRole
    active = {
        R.Window: WINDOW,
        R.WindowText: TEXT,
        R.Base: PANEL,
        R.AlternateBase: PANEL_ALT,
        R.Text: TEXT,
        R.Button: BUTTON,
        R.ButtonText: TEXT,
        R.Highlight: SELECTION,
        R.HighlightedText: "#ffffff",
        R.ToolTipBase: POPUP,
        R.ToolTipText: TEXT,
        R.PlaceholderText: TEXT_MUTED,
        R.Light: "#4a4a4a",
        R.Midlight: "#3a3a3a",
        R.Mid: "#262626",
        R.Dark: "#151515",
        R.Shadow: "#000000",
        R.Link: ACCENT_LIGHT,
        R.LinkVisited: "#c4a1f5",
    }
    if hasattr(R, "Accent"):  # Qt 6.6+
        active[R.Accent] = SELECTION
    inactive = dict(active)
    inactive[R.Highlight] = SELECTION_INACTIVE
    inactive[R.HighlightedText] = "#ffffff"
    disabled = dict(active)
    disabled.update({
        R.WindowText: TEXT_DISABLED,
        R.Text: TEXT_DISABLED,
        R.ButtonText: TEXT_DISABLED,
        R.Highlight: "#3a3a3a",
        R.HighlightedText: "#9a9a9a",
        R.PlaceholderText: "#5a5a5a",
        R.Button: "#262626",
        R.Base: "#252525",
        R.Link: "#4f7d93",
        R.LinkVisited: "#6f5f86",
        R.ToolTipText: "#9a9a9a",
    })
    if hasattr(R, "Accent"):
        inactive[R.Accent] = SELECTION_INACTIVE
        disabled[R.Accent] = "#3a3a3a"
    G = QPalette.ColorGroup
    for group, roles in ((G.Active, active), (G.Inactive, inactive), (G.Disabled, disabled)):
        for role, color in roles.items():
            pal.setColor(group, role, QColor(color))
        # BrightText: keep the system's (white in KDE's Breeze and Breeze Dark). Under the KDE
        # platform theme Qt does not restore an overridden BrightText when the app goes back to
        # the system palette, so a different value here would leak into the Default theme.
        pal.setColor(group, R.BrightText, system_palette.color(group, R.BrightText))
    return pal


def _url(path):
    return path.replace("\\", "/").replace('"', '\\"')


class DarkTheme(Theme):
    key = "dark"
    label = "Dark"
    description = "Dark gray with white text and blue highlights, like Windows 11 dark mode."

    def icon_theme(self):
        return "breeze-dark"  # icons drawn for dark backgrounds (the desktop may use the other set)

    def style_name(self):
        # Breeze draws the cleanest scroll bars, check boxes and combo boxes with this palette
        # (Fusion looks dated: boxy scroll bars with arrows, tiny check boxes). Fusion only if
        # the Breeze style is not installed.
        return "Breeze" if "breeze" in (k.lower() for k in QStyleFactory.keys()) else "Fusion"

    def palette(self, system_palette):
        return _palette(system_palette)

    def accents(self):
        return {k: _pre_lift(v) for k, v in GRAPH.items()}

    def heat_ramp(self):
        # low: barely tinted dark gold, high: amber. White text stays readable on both ends.
        return {"dark": ((0x3d, 0x36, 0x20), (0x9a, 0x5e, 0x00))}

    def status_colors(self):
        return {"good": "#6ccb5f", "busy": "#f2c94c", "bad": "#ff99a4", "off": "#9d9d9d"}

    def stylesheet(self):
        pill = _url(asset_path("dark", "nav_pill.svg"))
        sort_up = _url(asset_path("dark", "sort_up.svg"))
        sort_down = _url(asset_path("dark", "sort_down.svg"))
        return f"""
/* ---- window chrome */
#topBar {{ background: {WINDOW}; border-bottom: 1px solid {BORDER}; }}
#navRail {{ background: {WINDOW}; color: {TEXT}; }}
#navRail::item {{ color: {TEXT}; }}
#navRail::item:selected {{
    background-color: {NAV_SELECTED};
    background-image: url("{pill}");
    background-repeat: no-repeat;
    background-position: left center;
    color: {TEXT};
}}
#navRail::item:hover:!selected {{ background: {NAV_HOVER}; }}
QStatusBar {{ background: {WINDOW}; color: {TEXT}; border-top: 1px solid {BORDER}; }}
QStatusBar QLabel {{ color: {TEXT_MUTED}; }}
QStatusBar::item {{ border: none; }}

/* ---- tables */
QHeaderView {{ background: {PANEL}; border: none; }}
QHeaderView::section {{
    background: {PANEL};
    color: {TEXT};
    border: none;
    border-right: 1px solid {BORDER};
    border-bottom: 1px solid {BORDER};
}}
QHeaderView::section:hover {{ background: {PANEL_ALT}; }}
QHeaderView::section:pressed {{ background: #383838; }}
/* sort chevron centred at the top edge like Windows 11 and the Processes header:
   pointing up for A to Z / smallest first (Qt draws ::up-arrow for that), down for the reverse */
QHeaderView::down-arrow, QHeaderView::up-arrow {{
    subcontrol-origin: margin;
    subcontrol-position: top center;
    top: 2px;
    width: 10px;
    height: 6px;
}}
QHeaderView::up-arrow {{ image: url("{sort_up}"); }}
QHeaderView::down-arrow {{ image: url("{sort_down}"); }}

/* ---- popups */
QToolTip {{ background: {POPUP}; color: {TEXT}; border: 1px solid {BORDER_STRONG}; padding: 4px; }}
"""


THEME = DarkTheme()
