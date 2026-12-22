"""Parses the search box text into words plus operators.

Syntax (all case-insensitive):
  word word        every word must match (name, path or hint)
  "exact phrase"   a phrase containing spaces
  -word            exclude paths containing word
  *.pdf  inv*26    wildcard against the file name (* and ?); include a \\ to match the full path
  re:^inv.*\\d+$   regular expression against the file name
  ext:pdf,docx     extensions          type:images      one of the type groups
  size:>10mb  size:<500kb  size:1mb..5mb
  modified:2026  modified:2026-03  modified:>2026-01-15  modified:today  modified:7d
  dir:D:\\work     under that folder   dir:invoices     parent folder path contains text
  drive:c,d        is:file | is:folder
  content:"text"   search inside indexed text files
"""
import fnmatch
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .search_types import TYPES

TOKEN_RE = re.compile(r'(?:"[^"]*"|[^\s"])+')
OPS = {"ext", "type", "size", "modified", "dir", "drive", "is", "content", "re"}
SIZE_UNITS = {"": 1, "b": 1, "k": 1 << 10, "kb": 1 << 10, "m": 1 << 20, "mb": 1 << 20,
              "g": 1 << 30, "gb": 1 << 30, "t": 1 << 40, "tb": 1 << 40}


@dataclass
class ParsedQuery:
    words: list = field(default_factory=list)
    neg: list = field(default_factory=list)
    wild: list = field(default_factory=list)      # (compiled regex, match_on_path)
    regexes: list = field(default_factory=list)
    exts: set = None
    kind: str = ""
    min_size: int = 0
    max_size: int = 0
    since: float = 0.0
    until: float = 0.0
    dirs: list = field(default_factory=list)
    drives: tuple = ()
    is_dir: object = None
    content: str = ""
    errors: list = field(default_factory=list)

    @property
    def has_constraints(self):
        return bool(self.wild or self.regexes or self.exts or self.kind or self.min_size
                    or self.max_size or self.since or self.until or self.dirs or self.drives
                    or self.is_dir is not None or self.content or self.neg)

    @property
    def empty(self):
        return not self.words and not self.has_constraints

    @property
    def plain(self):
        """Only plain words (eligible for fuzzy matching)."""
        return bool(self.words) and not (self.wild or self.regexes or self.content)


def parse_size(text):
    m = re.fullmatch(r"([\d.]+)\s*([a-z]*)", text.strip().lower())
    if not m or m.group(2) not in SIZE_UNITS:
        raise ValueError(f"bad size '{text}'")
    return int(float(m.group(1)) * SIZE_UNITS[m.group(2)])


def _period(text):
    """'2026', '2026-03', '2026-03-15' -> (start_ts, end_ts)."""
    parts = [int(p) for p in text.split("-")]
    if len(parts) == 1:
        a, b = datetime(parts[0], 1, 1), datetime(parts[0] + 1, 1, 1)
    elif len(parts) == 2:
        y, m = parts
        a, b = datetime(y, m, 1), datetime(y + (m == 12), m % 12 + 1, 1)
    elif len(parts) == 3:
        a = datetime(*parts)
        b = a + timedelta(days=1)
    else:
        raise ValueError
    return a.timestamp(), b.timestamp()


def parse_date(value, now=None):
    """Returns (since, until); 0 means unbounded."""
    now = now or time.time()
    v = value.strip().lower()
    day0 = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
    if v and v[0] in "<>":
        op, rest = v[0], v[1:]
        a, b = _period(rest)
        return (a, 0) if op == ">" else (0, a)
    if v == "today":
        return day0.timestamp(), 0
    if v == "yesterday":
        return (day0 - timedelta(days=1)).timestamp(), day0.timestamp()
    m = re.fullmatch(r"(\d+)([dwmy])", v)
    if m:
        days = int(m.group(1)) * {"d": 1, "w": 7, "m": 30, "y": 365}[m.group(2)]
        return now - days * 86400, 0
    return _period(v)


def _unquote(v):
    return v[1:-1] if len(v) >= 2 and v[0] == v[-1] == '"' else v


def parse(text, now=None):
    pq = ParsedQuery()
    drives = []
    for tok in TOKEN_RE.findall(text):
        neg = tok.startswith("-") and len(tok) > 1
        body = tok[1:] if neg else tok
        m = re.match(r"^(\w+):(.*)$", body, re.S)
        if m and m.group(1).lower() in OPS and m.group(2) and not neg:
            op, val = m.group(1).lower(), _unquote(m.group(2))
            try:
                _apply_op(pq, op, val, drives, now)
            except (ValueError, re.error) as e:
                pq.errors.append(f"{op}:{val} ({e})")
            continue
        word = _unquote(body).lower()
        if not word:
            continue
        if neg:
            pq.neg.append(word)
        elif "*" in word or "?" in word:
            on_path = "\\" in word or "/" in word
            rx = re.compile(fnmatch.translate(word.replace("/", "\\")), re.S)
            pq.wild.append((rx, on_path))
        else:
            pq.words.append(word)
    pq.drives = tuple(drives)
    return pq


def _apply_op(pq, op, val, drives, now):
    low = val.lower()
    if op == "ext":
        pq.exts = (pq.exts or set()) | {e.strip().lstrip(".") for e in low.split(",") if e.strip()}
    elif op == "type":
        for k in TYPES:
            if k.lower().startswith(low.rstrip("s")):
                pq.kind = k
                return
        raise ValueError("unknown type")
    elif op == "size":
        m = re.fullmatch(r"(>=|<=|>|<|=)?(.+)", low)
        if ".." in low:
            a, b = low.split("..", 1)
            if a:
                pq.min_size = parse_size(a)
            if b:
                pq.max_size = parse_size(b)
        elif m.group(1) in (">", ">="):
            pq.min_size = parse_size(m.group(2)) + (m.group(1) == ">")
        elif m.group(1) in ("<", "<="):
            pq.max_size = parse_size(m.group(2)) - (m.group(1) == "<")
        else:
            pq.min_size = pq.max_size = parse_size(m.group(2))
    elif op == "modified":
        since, until = parse_date(low, now)
        pq.since = max(pq.since, since)
        pq.until = until if not pq.until else min(pq.until, until or pq.until)
    elif op == "dir":
        pq.dirs.append(low.replace("/", "\\").rstrip("\\"))
    elif op == "drive":
        for d in low.split(","):
            d = d.strip().rstrip(":\\/")
            if len(d) == 1 and d.isalpha():
                drives.append(d + ":")
    elif op == "is":
        if low in ("folder", "dir", "directory"):
            pq.is_dir = True
        elif low == "file":
            pq.is_dir = False
        else:
            raise ValueError("use is:file or is:folder")
    elif op == "content":
        pq.content = val
    elif op == "re":
        pq.regexes.append(re.compile(val, re.I))
