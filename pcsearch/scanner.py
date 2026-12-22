"""Walks the configured roots with os.scandir and upserts into the files table."""
import fnmatch
import logging
import os
import threading
import time
from dataclasses import dataclass, field

log = logging.getLogger("pcsearch.scanner")

ATTR_HIDDEN = 0x2
ATTR_SYSTEM = 0x4
BATCH = 2000
LONG_PATH_AT = 240

UPSERT = """
INSERT INTO files(path, name, extension, is_folder, size, modified_at, last_seen_at)
VALUES(?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(path) DO UPDATE SET
    name=excluded.name, extension=excluded.extension, is_folder=excluded.is_folder,
    size=excluded.size, modified_at=excluded.modified_at, last_seen_at=excluded.last_seen_at
"""


def longpath(path):
    """Prefix with \\\\?\\ so paths over the classic 260-char limit work."""
    if len(path) >= LONG_PATH_AT and not path.startswith("\\\\"):
        return "\\\\?\\" + os.path.normpath(path)
    return path


@dataclass
class ScanResult:
    count: int = 0
    errors: int = 0
    cancelled: bool = False
    seconds: float = 0.0
    fast_roots: list = field(default_factory=list)
    notes: list = field(default_factory=list)


class Excluder:
    """Exclusion rules: full paths (prefix match) and folder-name patterns."""

    def __init__(self, excludes=()):
        self.full = set()
        self.names = []
        for e in excludes:
            e = e.strip().rstrip("\\/")
            if not e:
                continue
            if "\\" in e or "/" in e or ":" in e:
                self.full.add(os.path.normpath(e).lower())
            else:
                self.names.append(e.lower())

    def excluded(self, path, name):
        """Is this single directory entry excluded?"""
        if os.path.normpath(path).lower() in self.full:
            return True
        nl = name.lower()
        return any(nl == p or fnmatch.fnmatchcase(nl, p) for p in self.names)

    def path_excluded(self, path):
        """Is `path` itself, or any folder above it, excluded?"""
        pl = os.path.normpath(path).lower()
        for f in self.full:
            if pl == f or pl.startswith(f + "\\"):
                return True
        if self.names:
            for part in pl.split("\\")[1:]:
                if any(part == p or fnmatch.fnmatchcase(part, p) for p in self.names):
                    return True
        return False


class Scanner:
    def __init__(self, db, roots, excludes=(), include_hidden=False, progress=None, stop=None):
        self.db = db
        self.roots = list(roots)
        self.include_hidden = include_hidden
        self.progress = progress
        self.stop = stop or threading.Event()
        self.excluder = excludes if isinstance(excludes, Excluder) else Excluder(excludes)

    @staticmethod
    def _is_link(entry):
        if entry.is_symlink():
            return True
        is_junction = getattr(entry, "is_junction", None)
        return bool(is_junction and is_junction())

    def run(self, scan_id=None, purge=True):
        t0 = time.time()
        conn = self.db.conn
        scan_id = scan_id or int(t0 * 1000)
        res = ScanResult()
        batch = []
        last_report = 0.0
        stack = [r for r in self.roots if os.path.isdir(longpath(r))]

        def flush():
            if batch:
                with conn:
                    conn.executemany(UPSERT, batch)
                batch.clear()

        while stack and not self.stop.is_set():
            d = stack.pop()
            now = time.time()
            if self.progress and now - last_report > 0.25:
                last_report = now
                self.progress(res.count, d)
            try:
                with os.scandir(longpath(d)) as it:
                    for entry in it:
                        try:
                            st = entry.stat(follow_symlinks=False)
                            attrs = getattr(st, "st_file_attributes", 0)
                            if not self.include_hidden and attrs & (ATTR_HIDDEN | ATTR_SYSTEM):
                                continue
                            is_dir = entry.is_dir(follow_symlinks=False)
                            if self._is_link(entry):
                                continue
                            name = entry.name
                            path = os.path.join(d, name)  # never carries the \\?\ prefix
                            if is_dir and self.excluder.excluded(path, name):
                                continue
                            ext = "" if is_dir else os.path.splitext(name)[1].lstrip(".").lower()
                            batch.append((path, name, ext, int(is_dir),
                                          0 if is_dir else st.st_size, int(st.st_mtime), scan_id))
                            res.count += 1
                            if is_dir:
                                stack.append(path)
                        except OSError as e:
                            res.errors += 1
                            log.debug("skip %s: %s", entry.name, e)
                if len(batch) >= BATCH:
                    flush()
            except OSError as e:
                res.errors += 1
                log.debug("cannot scan %s: %s", d, e)

        flush()
        if self.stop.is_set():
            res.cancelled = True
        elif purge:
            with conn:  # anything not seen this pass is gone (or newly excluded)
                conn.execute("DELETE FROM files WHERE last_seen_at < ?", (scan_id,))
        res.seconds = time.time() - t0
        return res
