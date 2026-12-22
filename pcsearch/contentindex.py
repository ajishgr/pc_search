"""Opt-in full-text index of text-like files (SQLite FTS5), limited to chosen folders."""
import os
import re

from .scanner import longpath

DEFAULT_EXTS = ["txt", "md", "py", "c", "h", "cpp", "cs", "java", "js", "ts", "json", "xml", "html",
                "css", "csv", "log", "ini", "yaml", "yml", "toml", "bat", "ps1", "sql", "tex", "rst"]
READ_LIMIT = 2 << 20


def _read_text(path, max_bytes):
    try:
        with open(longpath(path), "rb") as f:
            data = f.read(min(max_bytes, READ_LIMIT * 4))
    except OSError:
        return None
    if b"\0" in data[:4096]:
        return None  # binary
    return data.decode("utf-8", "ignore")


def _range(folder):
    f = os.path.normpath(folder).rstrip("\\") + "\\"
    return f, f[:-1] + "]"  # ']' sorts right after '\'


def index_contents(db, folders, exts, max_bytes=2 << 20, progress=None, stop=None):
    """Index (or refresh) the text of files under `folders`. Returns (indexed, removed)."""
    if not db.has_fts:
        raise RuntimeError("this SQLite build has no FTS5 support")
    conn = db.conn
    exts = [e.lower().lstrip(".") for e in exts]
    ph = ",".join("?" * len(exts))
    seen = set()
    indexed = 0
    for folder in folders:
        lo, hi = _range(folder)
        rows = conn.execute(
            f"SELECT path, modified_at, size FROM files WHERE is_folder=0 AND path >= ? AND path < ? "
            f"AND extension IN ({ph})", (lo, hi, *exts)).fetchall()
        for path, mtime, size in rows:
            if stop and stop.is_set():
                return indexed, 0
            seen.add(path)
            if size > max_bytes:
                continue
            row = conn.execute("SELECT id, mtime FROM content_meta WHERE path=?", (path,)).fetchone()
            if row and row[1] == mtime:
                continue
            text = _read_text(path, max_bytes)
            if text is None:
                continue
            with conn:
                if row:
                    conn.execute("DELETE FROM content WHERE rowid=?", (row[0],))
                    conn.execute("UPDATE content_meta SET mtime=? WHERE id=?", (mtime, row[0]))
                    rid = row[0]
                else:
                    rid = conn.execute("INSERT INTO content_meta(path, mtime) VALUES(?, ?)",
                                       (path, mtime)).lastrowid
                conn.execute("INSERT INTO content(rowid, path, body) VALUES(?, ?, ?)", (rid, path, text))
            indexed += 1
            if progress and indexed % 50 == 0:
                progress(indexed, path)
    # drop entries for files that vanished or are no longer in a content folder
    removed = 0
    for rid, path in conn.execute("SELECT id, path FROM content_meta").fetchall():
        if path not in seen:
            with conn:
                conn.execute("DELETE FROM content WHERE rowid=?", (rid,))
                conn.execute("DELETE FROM content_meta WHERE id=?", (rid,))
            removed += 1
    return indexed, removed


def fts_query(text):
    """Turn free text into a safe FTS5 query: every term required, last one a prefix."""
    terms = re.findall(r"\w+", text, re.U)
    if not terms:
        return ""
    return " ".join(f'"{t}"' for t in terms[:-1]) + (" " if len(terms) > 1 else "") + f'"{terms[-1]}"*'


def search(db, text, limit=20000):
    q = fts_query(text)
    if not q or not db.has_fts:
        return []
    return [r[0] for r in db.conn.execute(
        "SELECT path FROM content WHERE content MATCH ? LIMIT ?", (q, limit))]


def count(db):
    return db.conn.execute("SELECT COUNT(*) FROM content_meta").fetchone()[0]
