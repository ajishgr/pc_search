"""Duplicate finder, folder-size map and file preview widgets."""
import os
import threading

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QImageReader, QPixmap
from PySide6.QtWidgets import (
    QApplication, QDialog, QDoubleSpinBox, QHBoxLayout, QLabel, QMenu, QMessageBox, QPlainTextEdit,
    QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from . import analysis, winactions


def fmt_size(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


class _PathTree(QTreeWidget):
    """Tree whose items carry a filesystem path in column 0's UserRole."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)
        self.itemDoubleClicked.connect(lambda it, _c: self._act(winactions.open_path, it))

    def _path(self, item):
        return item.data(0, Qt.ItemDataRole.UserRole) if item else None

    def _act(self, fn, item):
        p = self._path(item)
        if p:
            try:
                fn(p)
            except OSError as e:
                QMessageBox.warning(self, "PCSearch", f"{p}\n\n{e}")

    def _menu(self, pos):
        item = self.itemAt(pos)
        if not self._path(item):
            return
        m = QMenu(self)
        m.addAction("Open", lambda: self._act(winactions.open_path, item))
        m.addAction("Show in Explorer", lambda: self._act(winactions.reveal_in_explorer, item))
        m.addAction("Copy path", lambda: QApplication.clipboard().setText(self._path(item)))
        m.exec(self.viewport().mapToGlobal(pos))


class DuplicateDialog(QDialog):
    progress = Signal(int, int)
    finished_scan = Signal(object)

    def __init__(self, parent, service):
        super().__init__(parent)
        self.setWindowTitle("Duplicate files")
        self.resize(900, 560)
        self.service = service
        self._stop = threading.Event()
        self._busy = False
        lay = QVBoxLayout(self)
        row = QHBoxLayout()
        row.addWidget(QLabel("Only files of at least"))
        self.min_mb = QDoubleSpinBox()
        self.min_mb.setRange(0.001, 100000)
        self.min_mb.setDecimals(3)
        self.min_mb.setValue(1)
        self.min_mb.setSuffix(" MB")
        row.addWidget(self.min_mb)
        self.go = QPushButton("Find duplicates")
        self.go.clicked.connect(self._toggle)
        row.addWidget(self.go)
        row.addStretch()
        lay.addLayout(row)
        self.info = QLabel("Compares size, then a 64 KB sample, then the whole file. Nothing is deleted.")
        lay.addWidget(self.info)
        self.tree = _PathTree()
        self.tree.setHeaderLabels(["File", "Size"])
        self.tree.setColumnWidth(0, 640)
        lay.addWidget(self.tree, 1)
        self.progress.connect(lambda d, t: self.info.setText(f"Comparing... {d:,} / {t:,} candidate files"))
        self.finished_scan.connect(self._done)

    def _toggle(self):
        if self._busy:
            self._stop.set()
            return
        self._busy = True
        self._stop.clear()
        self.go.setText("Stop")
        self.tree.clear()
        records = list(self.service.records())
        min_size = int(self.min_mb.value() * (1 << 20))

        def work():
            try:
                res = analysis.find_duplicates(records, min_size, self.progress.emit, self._stop)
            except Exception as e:
                res = e
            self.finished_scan.emit(res)

        threading.Thread(target=work, daemon=True).start()

    def _done(self, res):
        self._busy = False
        self.go.setText("Find duplicates")
        if isinstance(res, Exception):
            self.info.setText(f"Failed: {res}")
            return
        wasted = 0
        for size, paths in res:
            wasted += size * (len(paths) - 1)
            top = QTreeWidgetItem([f"{len(paths)} identical files", f"{fmt_size(size)} each"])
            f = top.font(0)
            f.setBold(True)
            top.setFont(0, f)
            for p in paths:
                it = QTreeWidgetItem([p, fmt_size(size)])
                it.setData(0, Qt.ItemDataRole.UserRole, p)
                top.addChild(it)
            self.tree.addTopLevelItem(top)
            top.setExpanded(True)
        self.info.setText(f"{len(res):,} groups, {fmt_size(wasted)} could be reclaimed."
                          + (" (stopped early)" if self._stop.is_set() else ""))

    def closeEvent(self, e):
        self._stop.set()
        super().closeEvent(e)


class FolderSizeDialog(QDialog):
    ready = Signal(object, object)
    TOP = 300

    def __init__(self, parent, service):
        super().__init__(parent)
        self.setWindowTitle("Folder sizes")
        self.resize(820, 600)
        lay = QVBoxLayout(self)
        self.info = QLabel("Calculating...")
        lay.addWidget(self.info)
        self.tree = _PathTree()
        self.tree.setHeaderLabels(["Folder", "Size", "Share of parent"])
        self.tree.setColumnWidth(0, 420)
        self.tree.setColumnWidth(1, 90)
        self.tree.itemExpanded.connect(self._expand)
        lay.addWidget(self.tree, 1)
        self.totals, self.kids = {}, {}
        self.ready.connect(self._ready)
        records = list(service.records())

        def work():
            t = analysis.folder_totals(records)
            self.ready.emit(t, analysis.children_map(t))

        threading.Thread(target=work, daemon=True).start()

    def _ready(self, totals, kids):
        self.totals, self.kids = totals, kids
        roots = kids.get("", [])
        grand = sum(totals[r] for r in roots) or 1
        self.info.setText(f"{fmt_size(grand)} in indexed files. Expand folders to see what takes the space; "
                          "right-click to open in Explorer. Sizes of files not yet read are skipped.")
        for r in roots:
            self._add(self.tree.invisibleRootItem(), r, grand)

    def _add(self, parent_item, path, parent_total):
        size = self.totals[path]
        share = size / parent_total if parent_total else 0
        bar = "█" * round(share * 20) + "░" * (20 - round(share * 20))
        label = path if path.endswith(":") else path.rpartition("\\")[2]
        it = QTreeWidgetItem([label, fmt_size(size), f"{bar} {share:.0%}"])
        it.setData(0, Qt.ItemDataRole.UserRole, path + ("\\" if path.endswith(":") else ""))
        it.setTextAlignment(1, Qt.AlignmentFlag.AlignRight)
        if self.kids.get(path):
            it.addChild(QTreeWidgetItem(["..."]))  # placeholder so the expander shows
        parent_item.addChild(it)

    def _expand(self, item):
        if item.childCount() == 1 and item.child(0).text(0) == "...":
            item.removeChild(item.child(0))
            path = item.data(0, Qt.ItemDataRole.UserRole).rstrip("\\") if item.data(0, Qt.ItemDataRole.UserRole) else ""
            total = self.totals.get(path, 0)
            for k in self.kids.get(path, [])[:self.TOP]:
                self._add(item, k, total)


class PreviewPane(QWidget):
    """Thumbnail for images, first lines of text files, listing for folders."""

    TEXT_EXTS = {"txt", "md", "py", "c", "h", "cpp", "cs", "java", "js", "ts", "json", "xml", "html", "css",
                 "csv", "log", "ini", "yaml", "yml", "toml", "bat", "ps1", "sql", "tex", "rst", "sh"}
    IMG_EXTS = {"jpg", "jpeg", "png", "gif", "bmp", "webp", "ico", "svg", "tif", "tiff"}

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.image = QLabel()
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image.setMinimumHeight(120)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        lay.addWidget(self.image, 1)
        lay.addWidget(self.text, 1)
        self.clear()

    def clear(self):
        self.image.hide()
        self.text.hide()

    def show_record(self, rec):
        self.clear()
        if rec is None or rec.missing:
            return
        try:
            if rec.is_dir:
                names = sorted(os.listdir(rec.path), key=str.lower)[:40]
                self.text.setPlainText("\n".join(names) + ("\n..." if len(names) == 40 else ""))
                self.text.show()
            elif rec.ext in self.IMG_EXTS and rec.size < 100 << 20:
                rd = QImageReader(rec.path)
                rd.setAutoTransform(True)
                sz = rd.size()
                if sz.isValid() and sz.width() > 0:
                    k = min(1.0, 360 / max(sz.width(), sz.height()))
                    rd.setScaledSize(sz * k)
                img = rd.read()
                if not img.isNull():
                    self.image.setPixmap(QPixmap.fromImage(img))
                    self.image.show()
            elif rec.ext in self.TEXT_EXTS and rec.size < 50 << 20:
                with open(rec.path, "rb") as f:
                    data = f.read(4096)
                if b"\0" not in data:
                    self.text.setPlainText(data.decode("utf-8", "replace"))
                    self.text.show()
        except OSError:
            pass
