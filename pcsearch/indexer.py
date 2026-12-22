"""Runs a full scan over all roots, using the fast MFT path where possible."""
import logging
import threading
import time

from . import fastindex
from .scanner import Excluder, ScanResult, Scanner

log = logging.getLogger("pcsearch.indexer")


def run_scan(db, roots, excludes, include_hidden=False, fast=False, progress=None, stop=None):
    t0 = time.time()
    stop = stop or threading.Event()
    excluder = Excluder(excludes)
    scan_id = int(t0 * 1000)
    total = ScanResult()
    if fast and not fastindex.is_admin():
        total.notes.append("Fast indexing needs administrator rights; used the normal scan.")
        fast = False
    for root in roots:
        if stop.is_set():
            break
        res = None
        if fast and fastindex.is_drive_root(root):
            try:
                res = fastindex.fast_scan(db, root, excluder, include_hidden, scan_id, progress, stop)
                total.fast_roots.append(root)
            except fastindex.FastIndexError as e:
                log.warning("fast index failed for %s: %s", root, e)
                total.notes.append(f"{root}: {e}; used the normal scan.")
        if res is None:
            res = Scanner(db, [root], excluder, include_hidden, progress, stop).run(scan_id, purge=False)
        total.count += res.count
        total.errors += res.errors
        total.cancelled = total.cancelled or res.cancelled
    if stop.is_set():
        total.cancelled = True
    else:
        with db.conn:
            db.conn.execute("DELETE FROM files WHERE last_seen_at < ?", (scan_id,))
    total.seconds = time.time() - t0
    return total
