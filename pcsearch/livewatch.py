"""Keeps the index current by watching the roots for file changes (watchdog / ReadDirectoryChangesW)."""
import logging
import os
import threading
import time

from .scanner import ATTR_HIDDEN, ATTR_SYSTEM, Excluder, Scanner, longpath, UPSERT
from .search import make_record

log = logging.getLogger("pcsearch.live")

try:
    from watchdog.events import FileSystemEventHandler
    from watchdog.observers import Observer
    AVAILABLE = True
except ImportError:  # optional dependency
    AVAILABLE = False
    FileSystemEventHandler = object

SETTLE = 2.0   # seconds of quiet before a batch of changes is applied
IGNORED = {"opened", "closed", "closed_no_write"}


class _Handler(FileSystemEventHandler):
    def __init__(self, owner):
        self.owner = owner

    def on_any_event(self, event):
        if event.event_type in IGNORED:
            return
        if event.event_type == "modified" and event.is_directory:
            return  # folder mtimes change constantly; the files inside report themselves
        self.owner.mark(event.src_path)
        dest = getattr(event, "dest_path", "")
        if dest:
            self.owner.mark(dest)


class LiveIndexer:
    def __init__(self, db, service, on_applied=None):
        self.db = db
        self.service = service
        self.on_applied = on_applied
        self._dirty = set()
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._observer = None
        self._thread = None
        self.excluder = Excluder()
        self.include_hidden = False

    def start(self, roots, excludes, include_hidden):
        self.stop()
        if not AVAILABLE:
            return False
        self.excluder = Excluder(excludes)
        self.include_hidden = include_hidden
        self._stop.clear()
        self._observer = Observer()
        started = 0
        for r in roots:
            if os.path.isdir(r):
                try:
                    self._observer.schedule(_Handler(self), r, recursive=True)
                    started += 1
                except OSError as e:
                    log.warning("cannot watch %s: %s", r, e)
        if not started:
            self._observer = None
            return False
        self._observer.daemon = True
        self._observer.start()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return True

    def stop(self):
        self._stop.set()
        self._wake.set()
        if self._observer:
            try:
                self._observer.stop()
            except Exception:
                pass
            self._observer = None
        if self._thread:
            self._thread.join(timeout=3)
            self._thread = None

    @property
    def running(self):
        return self._observer is not None

    def mark(self, path):
        path = os.path.normpath(path)
        if self.excluder.path_excluded(path):
            return
        with self._lock:
            self._dirty.add(path)
        self._wake.set()

    def _loop(self):
        while not self._stop.is_set():
            self._wake.wait()
            self._wake.clear()
            if self._stop.is_set():
                break
            # let a burst of events settle
            last = -1
            while last != len(self._dirty) and not self._stop.is_set():
                last = len(self._dirty)
                time.sleep(SETTLE)
            with self._lock:
                batch, self._dirty = self._dirty, set()
            if batch:
                try:
                    self.process(batch)
                except Exception:
                    log.exception("live update failed")

    def process(self, paths):
        """Bring the DB and the in-memory index in line with the filesystem for `paths`."""
        conn = self.db.conn
        upserts, deleted = [], []
        now = int(time.time() * 1000)
        rows = []
        for p in sorted(paths):
            try:
                st = os.stat(longpath(p), follow_symlinks=False)
            except OSError:
                deleted.append(p)
                continue
            attrs = getattr(st, "st_file_attributes", 0)
            if not self.include_hidden and attrs & (ATTR_HIDDEN | ATTR_SYSTEM):
                continue
            if os.path.islink(longpath(p)) or (hasattr(os.path, "isjunction") and os.path.isjunction(longpath(p))):
                continue
            is_dir = os.path.isdir(longpath(p))
            name = os.path.basename(p) or p
            if is_dir and self.excluder.excluded(p, name):
                continue
            ext = "" if is_dir else os.path.splitext(name)[1].lstrip(".").lower()
            size = 0 if is_dir else st.st_size
            rows.append((p, name, ext, int(is_dir), size, int(st.st_mtime), now))
            upserts.append(make_record(p, name, ext, is_dir, size, int(st.st_mtime)))
            if is_dir and not conn.execute("SELECT 1 FROM files WHERE path=?", (p,)).fetchone():
                # new or moved-in folder: index everything below it too
                sub = Scanner(self.db, [p], self.excluder, self.include_hidden)
                sub.run(scan_id=now, purge=False)
                for r in conn.execute("SELECT path, name, extension, is_folder, size, modified_at FROM files "
                                      "WHERE path > ? AND path < ?", (p + "\\", p + "]")):
                    upserts.append(make_record(*r))
        with conn:
            if rows:
                conn.executemany(UPSERT, rows)
            for p in deleted:
                conn.execute("DELETE FROM files WHERE path=? OR (path > ? AND path < ?)",
                             (p, p + "\\", p + "]"))
        self.service.apply_changes(upserts, deleted)
        if self.on_applied:
            self.on_applied(len(upserts), len(deleted))
