"""Duplicate finder and folder-size totals (no GUI code)."""
import hashlib
import os
from collections import defaultdict

from .scanner import longpath

HEAD = 64 * 1024
CHUNK = 1 << 20


def _hash(path, limit=None):
    h = hashlib.blake2b(digest_size=20)
    try:
        with open(longpath(path), "rb") as f:
            if limit:
                h.update(f.read(limit))
            else:
                while True:
                    b = f.read(CHUNK)
                    if not b:
                        break
                    h.update(b)
    except OSError:
        return None
    return h.digest()


def find_duplicates(records, min_size=1 << 20, progress=None, stop=None):
    """Group identical files. Returns [(size, [paths])] sorted by wasted space, largest first.

    Narrows candidates by size, then by a hash of the first 64 KB, then by a full-content hash.
    """
    by_size = defaultdict(list)
    for r in records:
        if not r.is_dir and not r.missing and r.size >= max(min_size, 1):
            by_size[r.size].append(r.path)
    cands = {s: p for s, p in by_size.items() if len(p) > 1}
    total = sum(len(p) for p in cands.values())
    done = 0
    groups = []
    for size, paths in cands.items():
        if stop and stop.is_set():
            break
        by_head = defaultdict(list)
        for p in paths:
            h = _hash(p, HEAD)
            if h is not None:
                by_head[h].append(p)
        for same_head in by_head.values():
            if len(same_head) < 2:
                continue
            if size <= HEAD:
                full = {None: same_head}
            else:
                full = defaultdict(list)
                for p in same_head:
                    if stop and stop.is_set():
                        break
                    h = _hash(p)
                    if h is not None:
                        full[h].append(p)
            for g in full.values():
                if len(g) > 1:
                    groups.append((size, sorted(g)))
        done += len(paths)
        if progress:
            progress(done, total)
    groups.sort(key=lambda g: -g[0] * (len(g[1]) - 1))
    return groups


def folder_totals(records):
    """Total file bytes under every folder. Keys are folder paths ('C:' for a drive root)."""
    totals = defaultdict(int)
    for r in records:
        if r.is_dir or r.size <= 0:
            continue
        d = r.path.rpartition("\\")[0]
        while d:
            totals[d] += r.size
            d = d.rpartition("\\")[0]
    return totals


def children_map(totals):
    kids = defaultdict(list)
    for k in totals:
        kids[k.rpartition("\\")[0]].append(k)
    for v in kids.values():
        v.sort(key=lambda k: -totals[k])
    return kids
