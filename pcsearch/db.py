"""SQLite storage: files index, hints, pins, settings."""
import json
import os
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    id           INTEGER PRIMARY KEY,
    path         TEXT NOT NULL UNIQUE,
    name         TEXT NOT NULL,
    extension    TEXT NOT NULL,
    is_folder    INTEGER NOT NULL,
    size         INTEGER NOT NULL,
    modified_at  INTEGER NOT NULL,
    last_seen_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS hints (
    path       TEXT PRIMARY KEY,
    tags       TEXT NOT NULL DEFAULT '',
    note       TEXT NOT NULL DEFAULT '',
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS pins (
    path  TEXT PRIMARY KEY,
    label TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS opens (
    path        TEXT PRIMARY KEY,
    count       INTEGER NOT NULL,
    last_opened INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS saved_searches (
    name  TEXT PRIMARY KEY,
    state TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS content_meta (
    id    INTEGER PRIMARY KEY,
    path  TEXT NOT NULL UNIQUE,
    mtime INTEGER NOT NULL
);
"""

FTS_SCHEMA = "CREATE VIRTUAL TABLE IF NOT EXISTS content USING fts5(path UNINDEXED, body)"


def default_db_path():
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "PCSearch" / "index.db"


class Database:
    """One SQLite file; every thread gets its own connection (WAL mode)."""

    def __init__(self, path=None):
        self.path = Path(path) if path else default_db_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        with self.conn:
            self.conn.executescript(SCHEMA)
        try:  # full-text search is optional (needs SQLite built with FTS5)
            with self.conn:
                self.conn.execute(FTS_SCHEMA)
            self.has_fts = True
        except sqlite3.OperationalError:
            self.has_fts = False

    @property
    def conn(self):
        c = getattr(self._local, "c", None)
        if c is None:
            c = sqlite3.connect(self.path, timeout=30)
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=NORMAL")
            self._local.c = c
        return c

    # files
    def file_count(self):
        return self.conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]

    def iter_files(self):
        return self.conn.execute(
            "SELECT path, name, extension, is_folder, size, modified_at FROM files")

    def get_file(self, path):
        return self.conn.execute(
            "SELECT path, name, extension, is_folder, size, modified_at FROM files WHERE path=?",
            (path,)).fetchone()

    # settings
    def get_setting(self, key, default=None):
        row = self.conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set_setting(self, key, value):
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES(?, ?)",
                              (key, json.dumps(value)))

    # hints
    def all_hints(self):
        return {p: (t, n) for p, t, n in self.conn.execute("SELECT path, tags, note FROM hints")}

    def set_hint(self, path, tags, note):
        tags, note = tags.strip(), note.strip()
        with self.conn:
            if not tags and not note:
                self.conn.execute("DELETE FROM hints WHERE path=?", (path,))
            else:
                self.conn.execute("INSERT OR REPLACE INTO hints(path, tags, note, updated_at) "
                                  "VALUES(?, ?, ?, ?)", (path, tags, note, int(time.time())))

    def delete_hint(self, path):
        with self.conn:
            self.conn.execute("DELETE FROM hints WHERE path=?", (path,))

    # pins
    def all_pins(self):
        return dict(self.conn.execute("SELECT path, label FROM pins"))

    def add_pin(self, path, label=""):
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO pins(path, label) VALUES(?, ?)", (path, label))

    def remove_pin(self, path):
        with self.conn:
            self.conn.execute("DELETE FROM pins WHERE path=?", (path,))

    def relink(self, old, new):
        """Move a hint and pin from `old` path to `new` (replacing any at `new`)."""
        with self.conn:
            for table in ("hints", "pins", "opens"):
                if self.conn.execute(f"SELECT 1 FROM {table} WHERE path=?", (old,)).fetchone():
                    self.conn.execute(f"DELETE FROM {table} WHERE path=?", (new,))
                    self.conn.execute(f"UPDATE {table} SET path=? WHERE path=?", (new, old))

    # open history
    def record_open(self, path):
        with self.conn:
            self.conn.execute(
                "INSERT INTO opens(path, count, last_opened) VALUES(?, 1, ?) "
                "ON CONFLICT(path) DO UPDATE SET count=count+1, last_opened=excluded.last_opened",
                (path, int(time.time())))

    def all_opens(self):
        return dict(self.conn.execute("SELECT path, count FROM opens"))

    # saved searches
    def all_saved(self):
        return {n: json.loads(st) for n, st in
                self.conn.execute("SELECT name, state FROM saved_searches ORDER BY name COLLATE NOCASE")}

    def save_search(self, name, state):
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO saved_searches(name, state) VALUES(?, ?)",
                              (name, json.dumps(state)))

    def delete_saved(self, name):
        with self.conn:
            self.conn.execute("DELETE FROM saved_searches WHERE name=?", (name,))
