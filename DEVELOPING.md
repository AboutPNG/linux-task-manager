# Developer notes: how the pieces fit

Layout:

```
task_manager.py        entry point + MainWindow (nav rail, search box, status bar, Settings page,
                       Run new task dialog, single instance, --check / --screenshot / --install)
tm/__init__.py         APP_NAME, APP_ID, VERSION
tm/common.py           run(), systemctl(), run_task() (background work), fmt_* formatters, heat_color(),
                       ACCENT colors, page_header(), command_button(), icon(), setup_tree(), confirm(),
                       settings helpers (setting/set_setting), .desktop helpers
tm/sampler.py          Sampler (collects one snapshot dict; documented at the top of the file) and
                       SamplerController (QTimer + background thread, emits snapshot(dict))
tm/context.py          AppContext passed to every page
tm/actions.py          process actions shared by pages: end_processes(), change_priority(),
                       build_process_menu() (right-click menu), PropertiesDialog, process_warnings()
tm/launcher.py         .desktop launcher + Ctrl+Shift+Esc global shortcut
tm/page_*.py           one module per page, each defines `class Page(QWidget)`
tm/proc_model.py       Processes page tree model;  tm/_table_model.py  model for Details/Users/History
tm/graphs.py           graph widgets for Performance
tm/themes/             theme engine (__init__.py), themes dark/cat, assets/<theme>/ art;
                       see tm/themes/THEMES.md. Changing theme rebuilds the MainWindow.
tests/smoke_test.py    offscreen end-to-end test (dummy processes + a dummy user service only)
```

## Page contract

Each `tm/page_<name>.py` defines:

```python
class Page(QWidget):
    title = "Processes"          # shown in the nav rail
    icon_name = "view-list-tree" # freedesktop/Breeze theme icon name
    searchable = True            # the top search box is enabled on this page

    def __init__(self, ctx):     # ctx: tm.context.AppContext
        ...                      # build UI; first widget is common.page_header(title, *buttons)

    def on_snapshot(self, snap): # called on EVERY refresh for EVERY page (even hidden ones).
        ...                      # Keep it cheap when not visible (if not self.isVisible(): just
                                 # store snap / record history and return).

    # optional
    def set_filter(self, text): ...      # search box text (searchable pages)
    def on_shown(self): ...              # page became current
    def select_pid(self, pid): ...       # ctx.goto("details", pid=123) lands here
    def select_unit(self, unit): ...     # ctx.goto("services", unit="foo.service")
    def shutdown(self): ...              # window closing (save state)
```

Page keys: processes, performance, history, startup, users, details, services, settings.

Rules:
- Never block the GUI thread on subprocesses: use `common.run_task(fn, *args, done=..., failed=...)`.
- Ending/killing/renicing processes goes through `tm.actions` (confirmations + pkexec are there).
- System-wide systemd units are changed with `common.systemctl("system", ...)`, which adds pkexec.
- Use `ctx.status(msg)` for status-bar messages, `ctx.refresh()` to force a new snapshot.
- Look: Windows 11 Task Manager. Light/dark follows the desktop Qt palette (use palette() roles, and
  `common.is_dark()` / `common.heat_color()` for the yellow "busy" cell shading).

## Testing

```
python3 task_manager.py --check
QT_QPA_PLATFORM=offscreen python3 task_manager.py --screenshot /some/dir    # one PNG per page
QT_QPA_PLATFORM=offscreen python3 task_manager.py --screenshot /some/dir --only performance,details
```
