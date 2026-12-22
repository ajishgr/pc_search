"""PySide6 front end."""
import base64
import csv
import os
import sys
import threading
import time
from datetime import datetime

from PySide6.QtCore import (QAbstractTableModel, QByteArray, QMimeData, QModelIndex, QRunnable, QStringListModel,
                          Qt, QThreadPool, QTimer, QUrl, Signal)
from PySide6.QtGui import QAction, QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QCompleter, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QListWidget, QMainWindow,
    QMenu, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QSpinBox, QStyle,
    QSystemTrayIcon, QTabWidget, QTableView, QToolButton, QVBoxLayout, QWidget, QSplitter,
)

from . import __author__, __version__, contentindex, fastindex, theme, winactions
from .db import Database
from .dialogs import DuplicateDialog, FolderSizeDialog, PreviewPane
from .hotkey import HotkeyManager
from .indexer import run_scan
from .livewatch import AVAILABLE as LIVE_AVAILABLE, LiveIndexer
from .search import Cancelled, Filters, Record, SearchService, LIMIT
from .search_types import TYPES
from .settings import DEFAULTS, Settings

APP_NAME = "PCSearch"


# ---------------------------------------------------------------- helpers
def fmt_size(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def fmt_time(ts):
    try:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts else ""
    except (OSError, ValueError, OverflowError):
        return ""


def day_label(ts):
    try:
        d = datetime.fromtimestamp(ts).date()
    except (OSError, ValueError, OverflowError):
        return "Unknown"
    delta = (datetime.now().date() - d).days
    if delta == 0:
        return "Today"
    if delta == 1:
        return "Yesterday"
    return d.strftime("%A, %d %B %Y")


def group_by_day(records):
    rows, last = [], None
    for r in records:
        label = day_label(r.mtime)
        if label != last:
            rows.append(label)
            last = label
        rows.append(r)
    return rows


# ---------------------------------------------------------------- model
class ResultsModel(QAbstractTableModel):
    COLS = ["Name", "Folder", "Modified", "Size", "Hints"]

    def __init__(self, service, style):
        super().__init__()
        self.service = service
        self._file_icon = style.standardIcon(QStyle.StandardPixmap.SP_FileIcon)
        self._dir_icon = style.standardIcon(QStyle.StandardPixmap.SP_DirIcon)
        self._orig = []
        self._rows = []

    def set_rows(self, rows):
        self.beginResetModel()
        self._orig = list(rows)
        self._rows = list(rows)
        self.endResetModel()

    def record(self, row):
        if 0 <= row < len(self._rows) and isinstance(self._rows[row], Record):
            return self._rows[row]
        return None

    def is_header(self, row):
        return 0 <= row < len(self._rows) and isinstance(self._rows[row], str)

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.COLS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.COLS[section]

    def flags(self, index):
        if self.is_header(index.row()):
            return Qt.ItemFlag.ItemIsEnabled
        return super().flags(index) | Qt.ItemFlag.ItemIsDragEnabled

    def mimeTypes(self):
        return ["text/uri-list"]

    def mimeData(self, indexes):
        md, seen, urls = QMimeData(), set(), []
        for i in indexes:
            r = self.record(i.row())
            if r and not r.missing and r.path not in seen:
                seen.add(r.path)
                urls.append(QUrl.fromLocalFile(r.path))
        md.setUrls(urls)
        return md

    def records(self):
        return [r for r in self._rows if isinstance(r, Record)]

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        item = self._rows[index.row()]
        col = index.column()
        if isinstance(item, str):
            if role == Qt.ItemDataRole.DisplayRole and col == 0:
                return item
            if role == Qt.ItemDataRole.FontRole:
                f = QFont()
                f.setBold(True)
                return f
            return None
        r = item
        if role == Qt.ItemDataRole.DisplayRole:
            if col == 0:
                return ("★ " if self.service.is_pinned(r.path) else "") + r.name
            if col == 1:
                folder = os.path.dirname(r.path)
                return folder + ("  (missing)" if r.missing else "")
            if col == 2:
                return fmt_time(r.mtime)
            if col == 3:
                return "" if r.is_dir or r.missing or r.size < 0 else fmt_size(r.size)
            if col == 4:
                h = self.service.hint_for(r.path)
                return h[0] if h else ""
        elif role == Qt.ItemDataRole.DecorationRole and col == 0:
            return self._dir_icon if r.is_dir else self._file_icon
        elif role == Qt.ItemDataRole.ToolTipRole:
            if col == 4:
                h = self.service.hint_for(r.path)
                return h[1] if h and h[1] else None
            return r.path
        elif role == Qt.ItemDataRole.ForegroundRole and r.missing:
            return Qt.GlobalColor.gray
        elif role == Qt.ItemDataRole.TextAlignmentRole and col == 3:
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        return None

    def sort_by(self, col, order):
        if col < 0:
            rows = list(self._orig)
        else:
            recs = [r for r in self._orig if isinstance(r, Record)]
            keys = {
                0: lambda r: r.name.lower(),
                1: lambda r: os.path.dirname(r.pl),
                2: lambda r: r.mtime,
                3: lambda r: r.size,
                4: lambda r: (self.service.hint_for(r.path) or ("",))[0].lower(),
            }
            rows = sorted(recs, key=keys[col], reverse=order == Qt.SortOrder.DescendingOrder)
        self.layoutAboutToBeChanged.emit()
        self._rows = rows
        self.layoutChanged.emit()


# ---------------------------------------------------------------- small widgets
class SearchEdit(QLineEdit):
    down = Signal()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Down:
            self.down.emit()
        elif e.key() == Qt.Key.Key_Escape:
            self.clear()
        else:
            super().keyPressEvent(e)


class StickyMenu(QMenu):
    """Menu whose checkable items toggle without closing it."""

    def mouseReleaseEvent(self, e):
        a = self.actionAt(e.pos())
        if a and a.isCheckable():
            a.trigger()
        else:
            super().mouseReleaseEvent(e)


class _Task(QRunnable):
    def __init__(self, fn, token, emit):
        super().__init__()
        self.fn, self.token, self.emit = fn, token, emit

    def run(self):
        try:
            res = self.fn()
        except Exception as e:  # report to the UI thread instead of dying silently
            res = e
        self.emit(self.token, res)


class HintDialog(QDialog):
    def __init__(self, parent, path, tags="", note=""):
        super().__init__(parent)
        self.setWindowTitle("Hint")
        self.resize(460, 260)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(path))
        form = QFormLayout()
        self.tags = QLineEdit(tags)
        self.tags.setPlaceholderText("e.g. tax 2026, thesis draft")
        self.note = QPlainTextEdit(note)
        form.addRow("Tags", self.tags)
        form.addRow("Note", self.note)
        lay.addLayout(form)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def values(self):
        return self.tags.text(), self.note.toPlainText()


class SettingsDialog(QDialog):
    def __init__(self, parent, settings):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.resize(600, 640)
        s = settings
        outer = QVBoxLayout(self)
        tabs = QTabWidget()
        outer.addWidget(tabs)

        # ---- Index tab
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.addWidget(QLabel("Drives / folders to index"))
        self.roots = QListWidget()
        self.roots.addItems(s.get("roots"))
        lay.addWidget(self.roots)
        row = QHBoxLayout()
        for text, fn in (("Add folder...", self._add_root_folder), ("Add drive...", self._add_root_drive),
                         ("Remove", lambda: self._remove(self.roots))):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch()
        lay.addLayout(row)

        lay.addWidget(QLabel("Excluded (full path, or a folder name / pattern like AppData, node_modules, *.tmp)"))
        self.excludes = QListWidget()
        self.excludes.addItems(s.get("excludes"))
        lay.addWidget(self.excludes)
        row = QHBoxLayout()
        for text, fn in (("Add folder...", self._add_excl_folder), ("Add name...", self._add_excl_name),
                         ("Remove", lambda: self._remove(self.excludes)),
                         ("Reset defaults", self._reset_excl)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch()
        lay.addLayout(row)

        self.hidden = QCheckBox("Include hidden and system files")
        self.hidden.setChecked(s.get("include_hidden"))
        self.live = QCheckBox("Keep the index up to date while running (watch for file changes)")
        self.live.setChecked(s.get("live_updates"))
        self.fast = QCheckBox("Fast indexing of whole drives through the NTFS file table "
                              "(needs administrator rights; file sizes load in the background)")
        self.fast.setChecked(s.get("fast_index"))
        self.rescan_start = QCheckBox("Re-scan when the app starts")
        self.rescan_start.setChecked(s.get("rescan_on_start"))
        self.rescan_hours = QSpinBox()
        self.rescan_hours.setRange(0, 168)
        self.rescan_hours.setSpecialValueText("off")
        self.rescan_hours.setSuffix(" h")
        self.rescan_hours.setValue(s.get("rescan_hours"))
        form = QFormLayout()
        form.addRow(self.hidden)
        form.addRow(self.live)
        form.addRow(self.fast)
        form.addRow(self.rescan_start)
        form.addRow("Periodic re-scan every", self.rescan_hours)
        lay.addLayout(form)
        tabs.addTab(page, "Index")

        # ---- General tab
        page = QWidget()
        form = QFormLayout(page)
        self.recent_days = QSpinBox()
        self.recent_days.setRange(1, 3650)
        self.recent_days.setValue(s.get("recent_days"))
        self.theme = QComboBox()
        for label, key in (("Follow Windows", "auto"), ("Light", "light"), ("Dark", "dark")):
            self.theme.addItem(label, key)
        self.theme.setCurrentIndex(max(0, self.theme.findData(s.get("theme"))))
        self.hotkey = QLineEdit(s.get("hotkey"))
        self.hotkey.setPlaceholderText("e.g. Ctrl+Alt+Space (empty = none)")
        self.tray = QCheckBox("Keep running in the system tray when the window is closed")
        self.tray.setChecked(s.get("close_to_tray"))
        self.startup = QCheckBox("Start with Windows (minimized to tray)")
        self.startup.setChecked(winactions.is_start_with_windows())
        form.addRow("Recent view covers last", self.recent_days)
        form.addRow("Theme", self.theme)
        form.addRow("Global hotkey to open", self.hotkey)
        form.addRow(self.tray)
        form.addRow(self.startup)
        tabs.addTab(page, "General")

        # ---- Content search tab
        page = QWidget()
        lay = QVBoxLayout(page)
        self.content_on = QCheckBox("Enable searching inside text files (content:word in the search box)")
        self.content_on.setChecked(s.get("content_enabled"))
        lay.addWidget(self.content_on)
        lay.addWidget(QLabel("Only files under these folders are read (Tools > Index file contents):"))
        self.content_folders = QListWidget()
        self.content_folders.addItems(s.get("content_folders"))
        lay.addWidget(self.content_folders)
        row = QHBoxLayout()
        b = QPushButton("Add folder...")
        b.clicked.connect(self._add_content_folder)
        row.addWidget(b)
        b = QPushButton("Remove")
        b.clicked.connect(lambda: self._remove(self.content_folders))
        row.addWidget(b)
        row.addStretch()
        lay.addLayout(row)
        form = QFormLayout()
        self.content_exts = QLineEdit(" ".join(s.get("content_exts")))
        self.content_mb = QSpinBox()
        self.content_mb.setRange(1, 200)
        self.content_mb.setSuffix(" MB")
        self.content_mb.setValue(int(s.get("content_max_mb")))
        form.addRow("File extensions", self.content_exts)
        form.addRow("Skip files larger than", self.content_mb)
        lay.addLayout(form)
        tabs.addTab(page, "Content search")

        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        outer.addWidget(bb)

    @staticmethod
    def _items(lw):
        return [lw.item(i).text() for i in range(lw.count())]

    @staticmethod
    def _remove(lw):
        for it in lw.selectedItems():
            lw.takeItem(lw.row(it))

    def _add_root_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Folder to index")
        if d:
            self.roots.addItem(os.path.normpath(d))

    def _add_root_drive(self):
        t, ok = QInputDialog.getText(self, "Add drive", "Drive letter (e.g. D):")
        t = t.strip().rstrip(":\\/").upper()
        if ok and len(t) == 1 and t.isalpha():
            self.roots.addItem(f"{t}:\\")

    def _add_excl_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Folder to exclude")
        if d:
            self.excludes.addItem(os.path.normpath(d))

    def _add_excl_name(self):
        t, ok = QInputDialog.getText(self, "Exclude", "Folder name or pattern:")
        if ok and t.strip():
            self.excludes.addItem(t.strip())

    def _add_content_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Folder whose text files should be searchable")
        if d:
            self.content_folders.addItem(os.path.normpath(d))

    def _reset_excl(self):
        self.excludes.clear()
        self.excludes.addItems(DEFAULTS["excludes"])

    def apply(self, settings):
        """Save; returns True if the scan configuration changed."""
        old = (settings.get("roots"), settings.get("excludes"), settings.get("include_hidden"))
        new = (self._items(self.roots), self._items(self.excludes), self.hidden.isChecked())
        settings.set("roots", new[0])
        settings.set("excludes", new[1])
        settings.set("include_hidden", new[2])
        settings.set("live_updates", self.live.isChecked())
        settings.set("fast_index", self.fast.isChecked())
        settings.set("rescan_on_start", self.rescan_start.isChecked())
        settings.set("rescan_hours", self.rescan_hours.value())
        settings.set("recent_days", self.recent_days.value())
        settings.set("theme", self.theme.currentData())
        settings.set("hotkey", self.hotkey.text().strip())
        settings.set("close_to_tray", self.tray.isChecked())
        settings.set("content_enabled", self.content_on.isChecked())
        settings.set("content_folders", self._items(self.content_folders))
        settings.set("content_exts", self.content_exts.text().replace(",", " ").split())
        settings.set("content_max_mb", self.content_mb.value())
        try:
            winactions.set_start_with_windows(self.startup.isChecked())
        except OSError as e:
            QMessageBox.warning(self, APP_NAME, f"Could not change the startup entry:\n{e}")
        return old != new


# ---------------------------------------------------------------- main window
class MainWindow(QMainWindow):
    bg_done = Signal(object, object)
    scan_progress = Signal(int, str)
    scan_done = Signal(object)
    live_applied = Signal(int, int)
    job_progress = Signal(str)
    job_done = Signal(str, object)

    MODES = [("Search", "search"), ("Recent", "recent"), ("Pinned", "pinned"), ("Hints", "hints")]

    def __init__(self, db):
        super().__init__()
        self.db = db
        self.settings = Settings(db)
        self.service = SearchService(db)
        self.pool = QThreadPool.globalInstance()
        self.search_pool = QThreadPool(self)
        self.search_pool.setMaxThreadCount(1)  # parallel scans only slow each other down
        self._gen = 0
        self._reloading = False
        self._reload_again = False
        self._scan_thread = None
        self._scan_stop = None
        self._first_scan = False
        self._quitting = False
        self.mode = "search"
        self._jobs = []
        self._job_thread = None
        self._job_stop = threading.Event()
        self.live = LiveIndexer(db, self.service, lambda a, d: self.live_applied.emit(a, d))
        self.hotkeys = HotkeyManager(self.show_window)

        self.setWindowTitle(APP_NAME)
        self.resize(1100, 680)
        self._build_ui()
        self._build_tray()

        self.bg_done.connect(self._on_bg)
        self.scan_progress.connect(self._on_scan_progress)
        self.scan_done.connect(self._on_scan_done)
        self.live_applied.connect(self._on_live_applied)
        self.job_progress.connect(lambda m: self.status.showMessage(m))
        self.job_done.connect(self._on_job_done)

        self._debounce = QTimer(self, singleShot=True, interval=120)
        self._debounce.timeout.connect(self._refresh)
        self._partial = QTimer(self, interval=8000)
        self._partial.timeout.connect(self._reload_async)
        self._live_refresh = QTimer(self, singleShot=True, interval=5000)
        self._live_refresh.timeout.connect(self._refresh)
        self._periodic = QTimer(self)
        self._periodic.timeout.connect(self.start_scan)
        self._apply_periodic()

        self._restore_ui()
        self._apply_hotkey()
        self._start_live()
        self._reload_async()

    # -- UI construction
    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        v = QVBoxLayout(central)

        top = QHBoxLayout()
        self.search = SearchEdit()
        self.search.setPlaceholderText("Type to search names, folders and hints...  (Ctrl+F)")
        f = self.search.font()
        f.setPointSize(f.pointSize() + 4)
        self.search.setFont(f)
        self.search.textChanged.connect(lambda _: self._debounce.start())
        self.search.returnPressed.connect(self._open_current_or_first)
        self.search.down.connect(self._focus_table)
        self.completer = QCompleter(QStringListModel(self.settings.get("history")), self)
        self.completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self.search.setCompleter(self.completer)
        self.search.setToolTip("Operators: ext:pdf  size:>10mb  modified:2026-03  dir:D:\\work  type:images  "
                               "-exclude  *.pdf  re:regex  content:text  is:folder  drive:c,d")
        top.addWidget(self.search, 1)
        self.saved_btn = QToolButton()
        self.saved_btn.setText("Saved \u25be")
        self.saved_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.saved_menu = QMenu(self)
        self.saved_menu.aboutToShow.connect(self._build_saved_menu)
        self.saved_btn.setMenu(self.saved_menu)
        top.addWidget(self.saved_btn)
        self.tools_btn = QToolButton()
        self.tools_btn.setText("Tools \u25be")
        self.tools_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        tm = QMenu(self)
        tm.addAction("Index file contents now", self.index_contents_now)
        tm.addAction("Find duplicate files...", lambda: DuplicateDialog(self, self.service).exec())
        tm.addAction("Folder sizes...", lambda: FolderSizeDialog(self, self.service).exec())
        tm.addAction("Export results to CSV...", self.export_csv)
        tm.addSeparator()
        tm.addAction("Restart as administrator", self.restart_as_admin)
        tm.addAction("About PCSearch", self.show_about)
        self._tools_menu = tm
        self.tools_btn.setMenu(tm)
        top.addWidget(self.tools_btn)
        self.rescan_btn = QPushButton("Re-scan")
        self.rescan_btn.clicked.connect(self.start_scan)
        top.addWidget(self.rescan_btn)
        b = QPushButton("Settings")
        b.clicked.connect(self.open_settings)
        top.addWidget(b)
        b = QPushButton("About")
        b.setToolTip("About PCSearch (F1)")
        b.clicked.connect(self.show_about)
        top.addWidget(b)
        v.addLayout(top)

        flt = QHBoxLayout()
        self.kind = QComboBox()
        self.kind.addItem("All types", "")
        for k in TYPES:
            self.kind.addItem(k, k)
        self.when = QComboBox()
        for label, key in [("Any date", "any"), ("Today", "today"), ("Last 7 days", "7"),
                           ("Last 30 days", "30"), ("Last year", "365")]:
            self.when.addItem(label, key)
        self.size = QComboBox()
        for label, n in [("Any size", 0), ("> 1 MB", 1 << 20), ("> 10 MB", 10 << 20),
                         ("> 100 MB", 100 << 20), ("> 1 GB", 1 << 30)]:
            self.size.addItem(label, n)
        self.scope = QComboBox()
        for label, key in [("Files & folders", "all"), ("Files only", "files"), ("Folders only", "folders")]:
            self.scope.addItem(label, key)
        for c in (self.kind, self.when, self.size, self.scope):
            c.currentIndexChanged.connect(lambda _: self._refresh())
            flt.addWidget(c)
        self.drive_btn = QToolButton()
        self.drive_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.drive_menu = StickyMenu(self)
        self.drive_btn.setMenu(self.drive_menu)
        flt.addWidget(self.drive_btn)
        self._rebuild_drive_menu()
        flt.addStretch()
        v.addLayout(flt)

        self.banner = QWidget()
        bl = QHBoxLayout(self.banner)
        bl.setContentsMargins(0, 0, 0, 0)
        self.banner_label = QLabel()
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setMaximumWidth(160)
        stop = QPushButton("Stop")
        stop.clicked.connect(self.stop_scan)
        bl.addWidget(self.banner_label, 1)
        bl.addWidget(self.progress)
        bl.addWidget(stop)
        self.banner.hide()
        v.addWidget(self.banner)

        split = QSplitter()
        self.splitter = split
        self.sidebar = QListWidget()
        self.sidebar.setMaximumWidth(140)
        for label, _ in self.MODES:
            self.sidebar.addItem(label)
        self.sidebar.setCurrentRow(0)
        self.sidebar.currentRowChanged.connect(self._set_mode)
        split.addWidget(self.sidebar)

        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        self.model = ResultsModel(self.service, self.style())
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableView.SelectionMode.ExtendedSelection)
        self.table.setDragEnabled(True)
        self.table.setDragDropMode(QTableView.DragDropMode.DragOnly)
        self.table.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(24)
        hh = self.table.horizontalHeader()
        hh.setSortIndicatorShown(True)
        hh.setSortIndicatorClearable(True)
        hh.setSectionsClickable(True)
        hh.setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        hh.sortIndicatorChanged.connect(self.model.sort_by)
        hh.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hh.setStretchLastSection(False)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for i, w in enumerate([300, 0, 130, 80, 160]):
            if w:
                self.table.setColumnWidth(i, w)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._context_menu)
        self.table.activated.connect(lambda _: self.act_open())
        self.table.selectionModel().currentRowChanged.connect(lambda *_: self._update_details())
        rv.addWidget(self.table, 1)

        self.details = QLabel()
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.details.setWordWrap(True)
        self.details.setMinimumHeight(70)
        self.details.setFrameShape(QLabel.Shape.StyledPanel)
        self.details.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.preview = PreviewPane()
        self.preview.setMaximumSize(380, 170)
        dl = QHBoxLayout()
        dl.addWidget(self.details, 1)
        dl.addWidget(self.preview)
        rv.addLayout(dl)

        btns = QHBoxLayout()
        self.btn_open = QPushButton("Open")
        self.btn_reveal = QPushButton("Show in Explorer")
        self.btn_copy = QPushButton("Copy path")
        self.btn_pin = QPushButton("Pin")
        self.btn_hint = QPushButton("Hint...")
        self.btn_open.clicked.connect(self.act_open)
        self.btn_reveal.clicked.connect(self.act_reveal)
        self.btn_copy.clicked.connect(self.act_copy)
        self.btn_pin.clicked.connect(self.act_pin)
        self.btn_hint.clicked.connect(self.act_hint)
        for b in (self.btn_open, self.btn_reveal, self.btn_copy, self.btn_pin, self.btn_hint):
            btns.addWidget(b)
        btns.addStretch()
        rv.addLayout(btns)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        v.addWidget(split, 1)

        self.status = self.statusBar()
        self.count_label = QLabel()
        self.status.addPermanentWidget(self.count_label)
        self.status.addPermanentWidget(QLabel(f"  {APP_NAME} {__version__} by {__author__}  "))

        # shortcuts
        for seq in ("Ctrl+F", "Ctrl+L"):
            QShortcut(QKeySequence(seq), self, activated=self._focus_search)
        QShortcut(QKeySequence("F5"), self, activated=self.start_scan)
        QShortcut(QKeySequence("F1"), self, activated=self.show_about)
        for i in range(4):
            QShortcut(QKeySequence(f"Ctrl+{i + 1}"), self,
                      activated=lambda i=i: self.sidebar.setCurrentRow(i))
        sc = QShortcut(QKeySequence.StandardKey.Copy, self.table, activated=self.act_copy)
        sc.setContext(Qt.ShortcutContext.WidgetShortcut)
        self._update_buttons()

    def _build_tray(self):
        self.tray = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(theme.app_icon(), self)
        self.tray.setToolTip(APP_NAME)
        menu = QMenu()
        menu.addAction("Show", self.show_window)
        menu.addAction("Re-scan", self.start_scan)
        menu.addSeparator()
        menu.addAction("About", self.show_about)
        menu.addAction("Quit", self.quit_app)
        self._tray_menu = menu
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda r: self.show_window() if r == QSystemTrayIcon.ActivationReason.Trigger else None)
        self.tray.show()

    # -- window management
    def show_window(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()
        self._focus_search()

    def quit_app(self):
        self._quitting = True
        self.close()

    def closeEvent(self, e):
        if not self._quitting and self.tray and self.settings.get("close_to_tray"):
            self.hide()
            e.ignore()
            return
        self._save_ui()
        self._gen += 1  # abort a running search
        self.stop_scan()
        self._job_stop.set()
        self.live.stop()
        self.hotkeys.unregister()
        for t in (self._scan_thread, self._job_thread):
            if t:
                t.join(timeout=3)
        if self.tray:
            self.tray.hide()
        e.accept()
        QApplication.quit()

    def _focus_search(self):
        self.search.setFocus()
        self.search.selectAll()

    def _focus_table(self):
        self.table.setFocus()
        if not self.table.currentIndex().isValid() and self.model.rowCount():
            self._select_first()

    def _select_first(self):
        for r in range(self.model.rowCount()):
            if self.model.record(r):
                self.table.setCurrentIndex(self.model.index(r, 0))
                return

    # -- querying
    def _set_mode(self, row):
        self.mode = self.MODES[row][1]
        hh = self.table.horizontalHeader()
        grouped = self.mode == "recent"
        hh.setSectionsClickable(not grouped)
        hh.setSortIndicatorShown(not grouped)
        hh.setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        self._refresh()

    def _index_drives(self):
        """Drive prefixes (e.g. 'c:') of the configured roots."""
        out = []
        for r in self.settings.get("roots"):
            d = os.path.splitdrive(r)[0].lower()
            if d and d not in out:
                out.append(d)
        return out

    def _rebuild_drive_menu(self):
        keep = {a.data() for a in self.drive_menu.actions() if a.isChecked() and a.data()}
        self.drive_menu.clear()
        for d in self._index_drives():
            a = self.drive_menu.addAction(d.upper())
            a.setCheckable(True)
            a.setData(d)
            a.setChecked(d in keep)
            a.toggled.connect(self._drives_changed)
        self.drive_menu.addSeparator()
        self.drive_menu.addAction("All drives", self._clear_drives)
        self._drives_changed()

    def _selected_drives(self):
        return tuple(a.data() for a in self.drive_menu.actions() if a.isChecked() and a.data())

    def _clear_drives(self):
        for a in self.drive_menu.actions():
            if a.isCheckable():
                a.blockSignals(True)
                a.setChecked(False)
                a.blockSignals(False)
        self._drives_changed()

    def _drives_changed(self, *_):
        sel = self._selected_drives()
        self.drive_btn.setText("Drives: " + (", ".join(d.upper() for d in sel) if sel else "all") + " ▾")
        self._refresh()

    def _filters(self):
        now = time.time()
        when = self.when.currentData()
        since = 0.0
        if when == "today":
            since = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        elif when != "any":
            since = now - int(when) * 86400
        return Filters(self.kind.currentData(), since, self.size.currentData(),
                       self.scope.currentData(), self._selected_drives())

    def _refresh(self):
        self._gen += 1
        gen, mode, text = self._gen, self.mode, self.search.text()
        flt, days = self._filters(), self.settings.get("recent_days")
        svc = self.service
        def work():
            try:
                return svc.query(mode, text, flt, days, cancelled=lambda: gen != self._gen)
            except Cancelled:
                return None  # stale, dropped by the generation check in _on_bg

        self.search_pool.clear()  # forget queued queries that have not started
        self._submit(work, ("search", gen, mode), self.search_pool)

    def _submit(self, fn, token, pool=None):
        (pool or self.pool).start(_Task(fn, token, self.bg_done.emit))

    def _reload_async(self):
        if self._reloading:
            self._reload_again = True
            return
        self._reloading = True
        self._submit(self.service.reload_files, ("reload",))

    def _on_bg(self, token, result):
        if isinstance(result, Exception):
            self.status.showMessage(f"Error: {result}", 8000)
            if token[0] == "reload":
                self._reloading = False
            return
        if token[0] == "reload":
            self._reloading = False
            self.count_label.setText(f"{self.service.count():,} items indexed")
            if self._reload_again:
                self._reload_again = False
                self._reload_async()
            self._refresh()
            return
        _, gen, mode = token
        if gen != self._gen:
            return
        rows, total, note = result
        if mode == "recent":
            rows = group_by_day(rows)
        self.model.set_rows(rows)
        self.table.clearSpans()
        for r in range(self.model.rowCount()):
            if self.model.is_header(r):
                self.table.setSpan(r, 0, 1, self.model.columnCount())
        self._select_first()
        if mode == "search" and not self.search.text().strip():
            msg = "Type to search"
        else:
            msg = f"{total:,} result{'s' if total != 1 else ''}"
            if total > LIMIT:
                msg += f" (showing first {LIMIT:,})"
            if note:
                msg += f" - {note}"
        self.status.showMessage(msg)
        self._update_details()

    # -- selection / actions
    def current(self):
        return self.model.record(self.table.currentIndex().row())

    def _update_buttons(self):
        r = self.current()
        for b in (self.btn_open, self.btn_reveal, self.btn_copy, self.btn_pin, self.btn_hint):
            b.setEnabled(r is not None)
        self.btn_pin.setText("Unpin" if r and self.service.is_pinned(r.path) else "Pin")

    def _update_details(self):
        self._update_buttons()
        r = self.current()
        if not r:
            self.details.setText("")
            self.preview.clear()
            return
        lines = [f"<b>{r.name}</b>" + (" &nbsp;<i>(file missing)</i>" if r.missing else ""),
                 r.path]
        if not r.missing:
            kind = "Folder" if r.is_dir else (fmt_size(r.size) if r.size >= 0 else "size not read yet")
            lines.append(f"{kind} &nbsp;&middot;&nbsp; modified {fmt_time(r.mtime)}")
        h = self.service.hint_for(r.path)
        if h:
            lines.append(f"Tags: {h[0]}" + (f" &nbsp;&middot;&nbsp; Note: {h[1]}" if h[1] else ""))
        self.details.setText("<br>".join(lines))
        self.preview.show_record(r)

    def _warn(self, msg):
        QMessageBox.warning(self, APP_NAME, msg)

    def _open_current_or_first(self):
        self._remember_query()
        if not self.current():
            self._select_first()
        self.act_open()

    def selected_records(self):
        rows = sorted({i.row() for i in self.table.selectionModel().selectedRows()})
        recs = [r for r in (self.model.record(x) for x in rows) if r]
        if not recs and self.current():
            recs = [self.current()]
        return recs

    def _note_use(self, rec):
        """Remember that this file was opened (ranking boost) and the query that found it."""
        self.db.record_open(rec.path)
        self.service.reload_meta()
        self._remember_query()

    def act_open(self):
        recs = self.selected_records()
        if len(recs) > 5 and QMessageBox.question(
                self, APP_NAME, f"Open {len(recs)} items?") != QMessageBox.StandardButton.Yes:
            return
        for r in recs:
            try:
                winactions.open_path(r.path)
                self._note_use(r)
            except OSError as e:
                self._warn(f"Could not open:\n{r.path}\n\n{e}")

    def act_reveal(self):
        r = self.current()
        if not r:
            return
        try:
            winactions.reveal_in_explorer(r.path)
            self._note_use(r)
        except OSError as e:
            self._warn(f"Could not show in Explorer:\n{r.path}\n\n{e}")

    def act_copy(self):
        recs = self.selected_records()
        if recs:
            QApplication.clipboard().setText("\n".join(os.path.normpath(r.path) for r in recs))
            self.status.showMessage("Path copied" if len(recs) == 1 else f"{len(recs)} paths copied", 3000)

    def act_pin(self):
        r = self.current()
        if not r:
            return
        if self.service.is_pinned(r.path):
            self.db.remove_pin(r.path)
        else:
            self.db.add_pin(r.path, r.name)
        self.service.reload_meta()
        self._refresh()

    def act_hint(self):
        r = self.current()
        if not r:
            return
        tags, note = self.service.hint_for(r.path) or ("", "")
        dlg = HintDialog(self, r.path, tags, note)
        if dlg.exec():
            self.db.set_hint(r.path, *dlg.values())
            self.service.reload_meta()
            self._refresh()

    def act_remove_hint(self):
        r = self.current()
        if r:
            self.db.delete_hint(r.path)
            self.service.reload_meta()
            self._refresh()

    def act_relink(self):
        r = self.current()
        if not r:
            return
        if r.is_dir:
            new = QFileDialog.getExistingDirectory(self, "Choose the new location")
        else:
            new, _ = QFileDialog.getOpenFileName(self, "Choose the new location", os.path.dirname(r.path))
        if new:
            self.db.relink(r.path, os.path.normpath(new))
            self.service.reload_meta()
            self._reload_async()

    def _context_menu(self, pos):
        r = self.model.record(self.table.indexAt(pos).row())
        if not r:
            return
        self.table.setCurrentIndex(self.table.indexAt(pos))
        m = QMenu(self)
        m.addAction("Open", self.act_open)
        m.addAction("Show in Explorer", self.act_reveal)
        m.addAction("Copy path", self.act_copy)
        m.addSeparator()
        m.addAction("Unpin" if self.service.is_pinned(r.path) else "Pin", self.act_pin)
        has_hint = self.service.hint_for(r.path) is not None
        m.addAction("Edit hint..." if has_hint else "Add hint...", self.act_hint)
        if has_hint:
            m.addAction("Remove hint", self.act_remove_hint)
        if r.missing:
            m.addAction("Re-link to new location...", self.act_relink)
        m.exec(self.table.viewport().mapToGlobal(pos))

    # -- scanning
    def start_scan(self):
        if self._scan_thread and self._scan_thread.is_alive():
            return
        roots = self.settings.get("roots")
        excludes = self.settings.get("excludes")
        hidden = self.settings.get("include_hidden")
        self._first_scan = self.db.file_count() == 0
        stop = threading.Event()
        self._scan_stop = stop
        fast = self.settings.get("fast_index")

        def work():
            try:
                res = run_scan(self.db, roots, excludes, hidden, fast,
                               progress=lambda n, d: self.scan_progress.emit(n, d), stop=stop)
            except Exception as e:
                res = e
            self.scan_done.emit(res)

        self._scan_thread = threading.Thread(target=work, daemon=True)
        self._scan_thread.start()
        self.banner_label.setText("Scanning..." + (
            " the first scan can take a while; you can already search the partial results."
            if self._first_scan else ""))
        self.banner.show()
        self.rescan_btn.setEnabled(False)
        if self._first_scan:
            self._partial.start()

    def stop_scan(self):
        if self._scan_stop:
            self._scan_stop.set()

    def _on_scan_progress(self, n, d):
        self.banner_label.setText(f"Scanning... {n:,} items   {d}")

    def _on_scan_done(self, res):
        self._partial.stop()
        self.banner.hide()
        self.rescan_btn.setEnabled(True)
        if isinstance(res, Exception):
            self.status.showMessage(f"Scan failed: {res}", 10000)
        else:
            tag = "stopped" if res.cancelled else "finished"
            how = " via NTFS file table" if res.fast_roots else ""
            extra = (" - " + " ".join(res.notes)) if res.notes else ""
            self.status.showMessage(
                f"Scan {tag}{how}: {res.count:,} items in {res.seconds:.0f}s "
                f"({res.errors} unreadable folders skipped){extra}", 15000)
            if res.fast_roots and not res.cancelled:
                self._queue_job("Reading file sizes", lambda stop: fastindex.backfill_sizes(
                    self.db, stop, lambda n, _l: self.job_progress.emit(f"Reading file sizes: {n:,} files")))
            if not res.cancelled and self.settings.get("content_enabled") and self.settings.get("content_folders"):
                self._queue_job("Indexing text", self._content_job)
        self._reload_async()

    # -- background jobs (one at a time)
    def _queue_job(self, name, fn):
        self._jobs.append((name, fn))
        self._pump_jobs()

    def _pump_jobs(self):
        if (self._job_thread and self._job_thread.is_alive()) or not self._jobs:
            return
        name, fn = self._jobs.pop(0)
        self._job_stop = threading.Event()
        stop = self._job_stop

        def work():
            try:
                res = fn(stop)
            except Exception as e:
                res = e
            self.job_done.emit(name, res)

        self._job_thread = threading.Thread(target=work, daemon=True)
        self._job_thread.start()
        self.status.showMessage(f"{name}...")

    def _on_job_done(self, name, res):
        if isinstance(res, Exception):
            self.status.showMessage(f"{name} failed: {res}", 10000)
        elif name == "Indexing text":
            self.status.showMessage(f"Text index updated: {res[0]:,} files read, {res[1]:,} removed "
                                    f"({contentindex.count(self.db):,} searchable)", 10000)
        else:
            self.status.showMessage(f"{name} finished", 5000)
            self._reload_async()
        self._job_thread = None
        self._pump_jobs()

    def _content_job(self, stop):
        s = self.settings
        return contentindex.index_contents(
            self.db, s.get("content_folders"), s.get("content_exts"), int(s.get("content_max_mb")) << 20,
            progress=lambda n, _p: self.job_progress.emit(f"Indexing text: {n:,} files read"), stop=stop)

    def index_contents_now(self):
        if not self.db.has_fts:
            self._warn("This Python's SQLite has no FTS5 support, so content search is unavailable.")
        elif not self.settings.get("content_enabled") or not self.settings.get("content_folders"):
            self._warn("Turn on content search and choose folders under Settings > Content search first.")
        else:
            self._queue_job("Indexing text", self._content_job)

    # -- live updates
    def _start_live(self):
        self.live.stop()
        if not self.settings.get("live_updates"):
            return
        if not LIVE_AVAILABLE:
            self.status.showMessage("Live updates need the 'watchdog' package (pip install watchdog)", 10000)
            return
        self.live.start(self.settings.get("roots"), self.settings.get("excludes"),
                        self.settings.get("include_hidden"))

    def _on_live_applied(self, added, removed):
        self.count_label.setText(f"{self.service.count():,} items indexed")
        if not self._live_refresh.isActive():  # files change constantly; don't re-search each time
            self._live_refresh.start()

    # -- hotkey, admin
    def _apply_hotkey(self):
        err = self.hotkeys.register(self.settings.get("hotkey"))
        if err:
            self.status.showMessage(f"Hotkey: {err}", 10000)

    def show_about(self):
        box = QMessageBox(self)
        box.setWindowTitle(f"About {APP_NAME}")
        box.setIconPixmap(theme.make_pixmap(96))
        box.setTextFormat(Qt.TextFormat.RichText)
        box.setText(
            f"<h3>{APP_NAME} {__version__}</h3>"
            "<p>PCSearch finds anything on your Windows PC in seconds. Search files and folders across "
            "all your drives by name, path, date, size, your own tags and notes, or the text inside them. "
            "Everything stays on your computer.</p>"
            f"<p>Created by <b>{__author__}</b></p>"
            f"<p style='color:gray'>{self.service.count():,} items indexed<br>"
            f"Index: {self.db.path}</p>")
        box.exec()

    def restart_as_admin(self):
        if fastindex.is_admin():
            QMessageBox.information(self, APP_NAME, "Already running as administrator.")
        elif fastindex.relaunch_as_admin():
            self.quit_app()

    # -- history, saved searches
    def _remember_query(self):
        t = self.search.text().strip()
        if not t:
            return
        h = [x for x in self.settings.get("history") if x.lower() != t.lower()]
        h = ([t] + h)[:50]
        self.settings.set("history", h)
        self.completer.setModel(QStringListModel(h, self.completer))

    def _capture_state(self):
        return {"text": self.search.text(), "mode": self.sidebar.currentRow(),
                "kind": self.kind.currentData(), "when": self.when.currentData(),
                "size": self.size.currentData(), "scope": self.scope.currentData(),
                "drives": list(self._selected_drives())}

    def _apply_state(self, st, with_text=True):
        for combo, key in ((self.kind, "kind"), (self.when, "when"), (self.size, "size"), (self.scope, "scope")):
            i = combo.findData(st.get(key))
            combo.blockSignals(True)
            combo.setCurrentIndex(max(0, i))
            combo.blockSignals(False)
        for a in self.drive_menu.actions():
            if a.isCheckable():
                a.blockSignals(True)
                a.setChecked(a.data() in st.get("drives", []))
                a.blockSignals(False)
        if with_text:
            self.search.blockSignals(True)
            self.search.setText(st.get("text", ""))
            self.search.blockSignals(False)
        self.sidebar.blockSignals(True)
        self.sidebar.setCurrentRow(min(max(st.get("mode", 0), 0), len(self.MODES) - 1))
        self.sidebar.blockSignals(False)
        self.mode = self.MODES[self.sidebar.currentRow()][1]
        self._drives_changed()

    def _build_saved_menu(self):
        m = self.saved_menu
        m.clear()
        m.addAction("Save current search...", self.save_current_search)
        saved = self.db.all_saved()
        if saved:
            m.addSeparator()
            for name, st in saved.items():
                m.addAction(name, lambda st=st: self._apply_state(st))
            dm = m.addMenu("Delete")
            for name in saved:
                dm.addAction(name, lambda n=name: self.db.delete_saved(n))

    def save_current_search(self):
        name, ok = QInputDialog.getText(self, "Save search", "Name for this search (text + filters):",
                                        text=self.search.text().strip())
        if ok and name.strip():
            self.db.save_search(name.strip(), self._capture_state())
            self.status.showMessage(f"Saved search '{name.strip()}'", 4000)

    # -- window layout memory
    def _save_ui(self):
        st = self._capture_state()
        st.pop("text")
        st.update({"geometry": bytes(self.saveGeometry().toBase64()).decode("ascii"),
                   "split": self.splitter.sizes(),
                   "cols": [self.table.columnWidth(i) for i in range(self.model.columnCount())]})
        self.settings.set("ui_state", st)

    def _restore_ui(self):
        st = self.settings.get("ui_state")
        if not st:
            return
        try:
            if st.get("geometry"):
                self.restoreGeometry(QByteArray.fromBase64(st["geometry"].encode("ascii")))
            if st.get("split"):
                self.splitter.setSizes(st["split"])
            for i, w in enumerate(st.get("cols", [])):
                if i != 1 and w > 20:
                    self.table.setColumnWidth(i, w)
            self._apply_state(st, with_text=False)
        except (TypeError, ValueError, KeyError):
            pass

    # -- export
    def export_csv(self):
        recs = self.model.records()
        if not recs:
            self._warn("There are no results to export.")
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export results", "results.csv", "CSV (*.csv)")
        if not path:
            return
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(["name", "folder", "path", "type", "size_bytes", "modified", "tags", "note"])
                for r in recs:
                    h = self.service.hint_for(r.path) or ("", "")
                    w.writerow([r.name, os.path.dirname(r.path), r.path, "folder" if r.is_dir else r.ext,
                                "" if r.is_dir or r.size < 0 else r.size, fmt_time(r.mtime), h[0], h[1]])
        except OSError as e:
            self._warn(f"Could not write the file:\n{e}")
            return
        self.status.showMessage(f"Exported {len(recs):,} rows to {path}", 6000)

    def _apply_periodic(self):
        self._periodic.stop()
        h = self.settings.get("rescan_hours")
        if h:
            self._periodic.start(h * 3600 * 1000)

    def open_settings(self):
        dlg = SettingsDialog(self, self.settings)
        if dlg.exec():
            changed = dlg.apply(self.settings)
            theme.apply_theme(QApplication.instance(), self.settings.get("theme"))
            self._apply_hotkey()
            self._start_live()
            self._rebuild_drive_menu()
            self._apply_periodic()
            self._refresh()
            if changed:
                self.start_scan()

    def first_run(self):
        if self.db.file_count() == 0 and not self.settings.get("first_run_shown"):
            self.settings.set("first_run_shown", True)
            QMessageBox.information(
                self, APP_NAME,
                "Welcome! PCSearch will now build an index of your files (C: by default).\n\n"
                "The first scan can take several minutes. You can search partial results while it runs, "
                "and change what is indexed under Settings.")
        if self.db.file_count() == 0 or self.settings.get("rescan_on_start"):
            self.start_scan()


def run(start_minimized=False):
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setQuitOnLastWindowClosed(False)
    db = Database()
    app.setWindowIcon(theme.app_icon())
    theme.apply_theme(app, Settings(db).get("theme"))
    win = MainWindow(db)
    win.setWindowIcon(theme.app_icon())
    if start_minimized and win.tray:
        pass  # stays in the tray
    else:
        win.show()
        win._focus_search()
    QTimer.singleShot(300, win.first_run)
    return app.exec()
