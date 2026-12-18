"""AppContext: the one object every tab receives. Gives access to the sampler, status bar and
navigation between tabs, without tabs importing the main window."""
from PySide6.QtCore import QObject, Signal


class AppContext(QObject):
    # emitted by goto(); the main window switches page and calls the page's select_* method
    navigate = Signal(str, dict)
    # emitted by status(); the main window shows it in its status bar
    status_message = Signal(str, int)
    # emitted when the search box text changes (the main window also calls tab.set_filter)
    filter_changed = Signal(str)

    def __init__(self, sampler, parent=None):
        super().__init__(parent)
        self.sampler = sampler   # tm.sampler.SamplerController: .snapshot signal, .last, .refresh_now()
        self.window = None       # set by the main window (QMainWindow) - use as dialog parent

    @property
    def last(self):
        """Latest snapshot dict (see tm/sampler.py) or None."""
        return self.sampler.last

    def goto(self, page, **kw):
        """Switch to a page: 'processes', 'performance', 'history', 'startup', 'users', 'details',
        'services', 'settings'. kw: pid=<int> (processes/details/users) or unit=<str> (services)."""
        self.navigate.emit(page, kw)

    def status(self, msg, ms=6000):
        self.status_message.emit(msg, ms)

    def refresh(self):
        """Ask for a new snapshot right away (e.g. after ending a process)."""
        self.sampler.refresh_now()
