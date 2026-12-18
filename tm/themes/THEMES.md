# Writing a theme

Read `tm/themes/__init__.py` first: it defines the `Theme` base class and every hook.

- One module per theme: `tm/themes/<key>.py` ending with `THEME = MyTheme()`.
- Shipped art in `tm/themes/assets/<key>/` (load with `themes.asset_path(key, name)`).
- User pictures/GIFs: `themes.user_images(key)` (folder `themes.user_dir(key)`); if the user put
  any there, show them (QMovie for .gif/.webp animations, QPixmap otherwise), scaled to fit with
  `Qt.KeepAspectRatio` + `Qt.SmoothTransformation`.
- `themes.animations_enabled()` is False when the user turned animations off: then show the
  first frame only and start no timers/movies.

## What the hooks change

| Hook | Effect |
|---|---|
| `style_name()` | Qt style for the whole app (`None` = keep the system Breeze style) |
| `palette(system)` | QPalette for the whole app (`None` = keep the system palette). Set every role in the Active, Inactive and Disabled groups (Window, WindowText, Base, AlternateBase, Text, Button, ButtonText, Highlight, HighlightedText, ToolTipBase, ToolTipText, PlaceholderText, Light, Midlight, Mid, Dark, Shadow, Link, BrightText). |
| `stylesheet()` | extra QSS appended to the base stylesheet in `task_manager.py` (`STYLE`) |
| `accents()` | graph colors (`common.ACCENT`: cpu, memory, swap, disk, network, gpu) |
| `heat_ramp()` | busy-cell shading (`common.HEAT_RAMP`); pages pick "dark" when the palette's window color is dark (`common.is_dark()`) |
| `status_colors()` | `common.STATUS_COLORS` (good, busy, bad, off) used on the Services page |
| `decorate(window)` | add art to the freshly built window (hook points listed in the docstring) |

Object names usable in QSS: `#topBar`, `#appTitle`, `#navRail` (QListWidget), `#navColumn`,
`#navFooter`, `#body` (central widget), `#pageTitle` (page headings). Pages use QTreeView,
QHeaderView, QToolButton (command buttons, autoRaise), QPushButton, QComboBox, QLineEdit,
QGroupBox, QCheckBox, QListWidget (Performance tiles), QScrollArea, QMenu, QToolTip,
QMessageBox, QDialog, QTabWidget (Properties), QPlainTextEdit (logs), QStatusBar.

## Rules

- Readability first: every page's text, selection, heat-shaded cells, graphs and disabled
  buttons must stay clearly readable. Check all 8 pages (processes, performance, history,
  startup, users, details, services, settings) plus a context menu and a dialog.
- Decorations must never cover table contents or catch clicks meant for the app (overlays get
  `Qt.WA_TransparentForMouseEvents`); keep them out of the way (top bar, nav footer, corners).
- Light on CPU: animations ≤ 15 fps; stop them while the window is minimized/hidden.
- Original art only. No copyrighted characters, logos, or art from third-party franchises,
  and nothing downloaded without permission. Draw your own (hand-written SVG, QPainter, or PIL;
  GIFs can be made by rendering frames and saving with PIL).
- The theme must never raise: `decorate()` errors are caught, but a half-decorated window looks
  broken, so test it.

## Testing

Use a throwaway config so the user's settings are untouched:

```
T=$(mktemp -d); XDG_CONFIG_HOME=$T XDG_DATA_HOME=$T/data TM_HISTORY_FILE=$T/h.json \
  QT_QPA_PLATFORM=offscreen python3 task_manager.py --theme <key> --screenshot <outdir>
```

writes one PNG per page. Look at every PNG.
