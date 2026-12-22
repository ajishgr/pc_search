"""In-memory search over the index, with filters, operators, ranking, hints and pins."""
import heapq
import os
import re
import time
from dataclasses import dataclass
from itertools import chain
from typing import NamedTuple

from . import contentindex
from .queryparse import parse
from .scanner import longpath
from .search_types import TYPES

LIMIT = 2000
FUZZY_BELOW = 3     # try typo-tolerant matching when fewer exact matches than this
CHUNK = 10000       # records handled between pauses


class Cancelled(Exception):
    """A newer query replaced this one."""


def _chunks(items, cancelled=None):
    """Slices of `items`, releasing the GIL between them so the window stays responsive."""
    for i in range(0, len(items), CHUNK):
        if cancelled and cancelled():
            raise Cancelled
        yield items[i:i + CHUNK]
        time.sleep(0.001)


class Record(NamedTuple):
    path: str
    name: str
    pl: str          # lower-cased path
    ext: str
    is_dir: bool
    size: int        # -1 = not read yet (fast MFT index)
    mtime: int
    missing: bool = False


@dataclass
class Filters:
    kind: str = ""        # key of TYPES, or "" for all
    since: float = 0.0    # only items modified at/after this timestamp
    min_size: int = 0
    scope: str = "all"    # all | files | folders
    drives: tuple = ()    # lower-case "c:" prefixes; empty means every drive


def make_record(path, name, ext, is_dir, size, mtime):
    return Record(path, name, path.lower(), ext, bool(is_dir), size, mtime)


def stat_record(path):
    """Build a Record from the filesystem; a `missing` one if the path is gone."""
    name = os.path.basename(path.rstrip("\\/")) or path
    try:
        st = os.stat(longpath(path))
    except OSError:
        return Record(path, name, path.lower(), "", False, 0, 0, True)
    is_dir = os.path.isdir(longpath(path))
    ext = "" if is_dir else os.path.splitext(name)[1].lstrip(".").lower()
    return make_record(path, name, ext, is_dir, 0 if is_dir else st.st_size, int(st.st_mtime))


def _variants(word):
    """Single-edit variants of a mistyped word that should appear as substrings (swap / drop a letter)."""
    out = set()
    for i in range(len(word) - 1):
        out.add(word[:i] + word[i + 1] + word[i] + word[i + 2:])
    if len(word) > 3:
        for i in range(len(word)):
            out.add(word[:i] + word[i + 1:])
    out.discard(word)
    return [v for v in out if len(v) >= 3]


def _fuzzy_pattern(word):
    """Regex for a mistyped word: itself, a single-edit variant, or (4+ letters) its letters in order."""
    if len(word) < 3:
        return re.compile(re.escape(word))
    alts = [re.escape(v) for v in [word] + _variants(word)]
    if len(word) >= 4:  # "[^b]*b" instead of ".*?b": no backtracking on long names
        alts.append(re.escape(word[0]) + "".join(
            f"[^{re.escape(c)}]*{re.escape(c)}" for c in word[1:]))
    return re.compile("|".join(alts))


class SearchService:
    def __init__(self, db):
        self.db = db
        self._records = []
        self._hints = {}        # path -> (tags, note)
        self._hint_text = {}    # lower path -> searchable lower text
        self._pins = {}         # path -> label
        self._pinned_lower = set()
        self._opens = {}        # lower path -> open count
        self.reload_meta()

    # loading
    def reload_meta(self):
        hints = self.db.all_hints()
        pins = self.db.all_pins()
        self._hint_text = {p.lower(): f"{t} {n}".lower() for p, (t, n) in hints.items()}
        self._pinned_lower = {p.lower() for p in pins}
        self._opens = {p.lower(): c for p, c in self.db.all_opens().items()}
        self._hints, self._pins = hints, pins

    def reload_files(self):
        recs = []
        rows = self.db.iter_files()
        while batch := rows.fetchmany(CHUNK):
            recs += [make_record(*row) for row in batch]
            time.sleep(0.001)
        # hinted/pinned items outside the index (e.g. excluded folders) stay findable
        for p in set(self._hints) | set(self._pins):
            if self.db.get_file(p) is None:
                rec = stat_record(p)
                if not rec.missing:
                    recs.append(rec)
        self._records = recs

    def apply_changes(self, upserts, deleted):
        """Incremental update from the live watcher. `deleted` paths drop their whole subtree."""
        up = {r.pl for r in upserts}
        dels = {d.lower() for d in deleted}
        prefixes = tuple(d.rstrip("\\") + "\\" for d in dels)
        recs = [r for r in self._records
                if r.pl not in up and r.pl not in dels and not r.pl.startswith(prefixes)]
        recs.extend(upserts)
        self._records = recs

    def count(self):
        return len(self._records)

    def records(self):
        return self._records

    def hint_for(self, path):
        return self._hints.get(path)

    def is_pinned(self, path):
        return path in self._pins

    def _lookup(self, path):
        row = self.db.get_file(path)
        if row and os.path.exists(longpath(path)):
            return make_record(*row)
        return stat_record(path)  # flags `missing` if the file is gone

    # querying
    def query(self, mode, text, flt, recent_days=14, limit=LIMIT, cancelled=None):
        """mode: search | recent | pinned | hints.  Returns (records, total_matches, note)."""
        pq = parse(text)
        notes = [f"ignored {e}" for e in pq.errors]
        words = pq.words
        q = " ".join(words)

        # operators combine with the filter bar
        kind = flt.kind or pq.kind
        since = max(flt.since, pq.since)
        until = pq.until
        min_size = max(flt.min_size, pq.min_size)
        max_size = pq.max_size
        drives = frozenset(set(flt.drives) & set(pq.drives) if flt.drives and pq.drives
                           else (flt.drives or pq.drives))
        scope = flt.scope
        if pq.is_dir is not None:
            scope = "folders" if pq.is_dir else "files"
        exts = set(TYPES.get(kind, ())) if kind else None
        if pq.exts is not None:
            exts = pq.exts if exts is None else exts & pq.exts

        if mode == "search":
            if pq.empty:
                return [], 0, ""
            source = self._records
        elif mode == "recent":
            if not since:
                since = time.time() - recent_days * 86400
            source = self._records
        elif mode == "pinned":
            source = [self._lookup(p) for p in self._pins]
        elif mode == "hints":
            source = [self._lookup(p) for p in self._hints]
        else:
            raise ValueError(mode)

        content_paths = None
        if pq.content:
            if not self.db.has_fts:
                return [], 0, "content search needs SQLite FTS5"
            content_paths = {p.lower() for p in contentindex.search(self.db, pq.content)}
            if not content_paths:
                return [], 0, "no indexed file contains that text"

        hints = self._hint_text
        wild, regexes, neg, dirs = pq.wild, pq.regexes, pq.neg, pq.dirs
        extra = bool(wild or regexes or neg or dirs or content_paths is not None)

        def passes(rec, check_words=True):
            pl = rec.pl
            if drives and pl[:2] not in drives:
                return False
            if check_words:
                for w in words:
                    if w not in pl:
                        h = hints.get(pl)
                        if h is None or w not in h:
                            return False
            if scope == "files" and rec.is_dir:
                return False
            if scope == "folders" and not rec.is_dir:
                return False
            if exts is not None and (rec.is_dir or rec.ext not in exts):
                return False
            if since and rec.mtime < since:
                return False
            if until and rec.mtime >= until:
                return False
            if min_size and rec.size < min_size:
                return False
            if max_size and not (0 <= rec.size <= max_size):
                return False
            if extra:
                if content_paths is not None and pl not in content_paths:
                    return False
                for n in neg:
                    if n in pl:
                        return False
                if wild or regexes:
                    nl = rec.name.lower()
                    for rx, on_path in wild:
                        if not rx.match(pl if on_path else nl):
                            return False
                    for rx in regexes:
                        if not rx.search(nl):
                            return False
                for d in dirs:
                    parent = pl.rpartition("\\")[0]
                    if (":" in d and not (parent + "\\").startswith(d + "\\")) or \
                            (":" not in d and d not in parent):
                        return False
            return True

        # cheap substring test first: most records fail it, and it skips the full check
        first = max(words, key=len) if words else ""
        hinted = {p for p, text in hints.items() if first in text}
        out = []
        for part in _chunks(source, cancelled):
            if first:
                part = [r for r in part if first in r.pl or r.pl in hinted]
            out += [rec for rec in part if passes(rec)]
        fuzzy = False
        if mode == "search" and len(out) < FUZZY_BELOW and pq.plain and not extra:
            tests = [(w, _fuzzy_pattern(w).search) for w in words]
            fz = []
            for part in _chunks(source, cancelled):
                for w, found in tests:  # in the path, or approximately in the name
                    part = [r for r in part if w in r.pl or found(r.pl, r.pl.rfind("\\") + 1)]
                fz += [rec for rec in part if passes(rec, False)]
            if len(fz) > len(out):
                have = {r.pl for r in out}
                out += [r for r in fz if r.pl not in have]
                fuzzy = True
                notes.append("includes approximate matches")

        total = len(out)
        if mode == "search":
            pinned, opens = self._pinned_lower, self._opens

            def key(rec):
                nl = rec.name.lower()
                if q and nl == q:
                    s = 0
                elif q and nl.startswith(q):
                    s = 1
                elif words and all(w in nl for w in words):
                    s = 2
                elif words and all(w in rec.pl for w in words):
                    s = 3
                elif not words:
                    s = 2
                else:
                    s = 4  # matched only through a hint (or approximately)
                if fuzzy and s >= 3:
                    s += 1
                if rec.pl in pinned:
                    s -= 0.5
                s -= min(opens.get(rec.pl, 0), 5) * 0.08  # files you open often float up
                return (s, -rec.mtime)

            best = []  # (rank, position, record), ranked a chunk at a time
            seen = 0
            for part in _chunks(out, cancelled):
                ranked = ((key(r), i, r) for i, r in enumerate(part, seen))
                best = heapq.nsmallest(limit, chain(best, ranked))
                seen += len(part)
            out = [r for _, _, r in best]
        elif mode == "recent":
            out.sort(key=lambda r: -r.mtime)
            out = out[:limit]
        else:
            out.sort(key=lambda r: r.name.lower())
            out = out[:limit]
        return out, total, "; ".join(notes)
