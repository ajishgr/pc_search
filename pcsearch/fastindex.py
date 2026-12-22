"""Fast whole-volume indexing by enumerating the NTFS master file table (FSCTL_ENUM_USN_DATA).

Needs administrator rights (raw volume handle). Records carry no file size and only the
USN timestamp, so rows are stored with size = -1 and filled in later by `backfill_sizes`.
"""
import ctypes
import os
import struct
import time
from ctypes import wintypes

from .scanner import ATTR_HIDDEN, ATTR_SYSTEM, BATCH, UPSERT, Excluder, ScanResult

FSCTL_QUERY_USN_JOURNAL = 0x900F4
FSCTL_ENUM_USN_DATA = 0x900B3
ERROR_HANDLE_EOF = 38
ATTR_DIRECTORY = 0x10
ROOT_RECORD = 5  # MFT record number of the volume's root directory
FILETIME_EPOCH = 116444736000000000


class FastIndexError(Exception):
    pass


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_as_admin(args=""):
    """Ask Windows (UAC) to start a new elevated copy of this program. True if launched."""
    import sys
    if getattr(sys, "frozen", False):
        exe, params = sys.executable, args
    else:
        exe = sys.executable
        script = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "run.py"))
        params = f'"{script}" {args}'
    return ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, None, 1) > 32


def is_drive_root(path):
    drive, rest = os.path.splitdrive(path)
    return bool(drive) and rest in ("", "\\", "/") and not drive.startswith("\\\\")


def parse_records(buf, length):
    """Yield (frn, parent_frn, filetime, attrs, name) from one FSCTL_ENUM_USN_DATA buffer."""
    off = 8  # first 8 bytes: next start FRN
    while off + 60 <= length:
        rec_len, major = struct.unpack_from("<IH", buf, off)
        if rec_len == 0:
            break
        if major == 2:
            frn, parent, _usn, ts = struct.unpack_from("<QQqq", buf, off + 8)
            attrs = struct.unpack_from("<I", buf, off + 52)[0]
            nlen, noff = struct.unpack_from("<HH", buf, off + 56)
            name = bytes(buf[off + noff: off + noff + nlen]).decode("utf-16-le", "replace")
            yield frn, parent, ts, attrs, name
        off += rec_len


def build_rows(entries, root, excluder, include_hidden, scan_id):
    """entries: iterable of (frn, parent, filetime, attrs, name) for one volume.

    Returns (rows, count) of files-table rows. Paths are built from the parent chain; entries
    whose chain does not reach the volume root (orphans) or that are excluded are dropped.
    """
    table = {frn: (parent, name, attrs, ts) for frn, parent, ts, attrs, name in entries}
    root = root.rstrip("\\/")
    paths = {}

    def is_root(frn):
        return (frn & 0xFFFFFFFFFFFF) == ROOT_RECORD

    def resolve(frn):
        chain = []
        cur = frn
        while cur not in paths and not is_root(cur):
            ent = table.get(cur)
            if ent is None or len(chain) > 4096:
                return None  # orphan or broken chain
            chain.append(cur)
            cur = ent[0]
        base = paths[cur] if cur in paths else root
        for f in reversed(chain):
            ent = table[f]
            if base is None or (not include_hidden and ent[2] & (ATTR_HIDDEN | ATTR_SYSTEM)):
                base = None  # below a hidden folder, like the normal scan
            else:
                base = base + "\\" + ent[1]
            paths[f] = base
        return paths.get(frn)

    rows = []
    for frn, (parent, name, attrs, ts) in table.items():
        if not include_hidden and attrs & (ATTR_HIDDEN | ATTR_SYSTEM):
            continue
        if name.startswith("$") and is_root(parent):
            continue  # $MFT, $LogFile ... metadata files live in the root
        if is_root(frn):
            continue
        p = resolve(frn)
        if not p or excluder.path_excluded(p):
            continue
        is_dir = bool(attrs & ATTR_DIRECTORY)
        ext = "" if is_dir else os.path.splitext(name)[1].lstrip(".").lower()
        mtime = max(0, (ts - FILETIME_EPOCH) // 10_000_000)
        rows.append((p, name, ext, int(is_dir), 0 if is_dir else -1, mtime, scan_id))
    return rows


def _open_volume(drive_letter):
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    h = k32.CreateFileW(f"\\\\.\\{drive_letter}:", 0x80000000, 3, None, 3, 0, None)
    if h in (None, wintypes.HANDLE(-1).value):
        raise FastIndexError(f"cannot open volume {drive_letter}: (error {ctypes.get_last_error()}); "
                             "administrator rights required")
    return k32, h


def enumerate_volume(drive_letter, stop=None, progress=None):
    """Yield every (frn, parent, filetime, attrs, name) on an NTFS volume."""
    k32, h = _open_volume(drive_letter)
    try:
        k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                        wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                        wintypes.LPVOID]
        jbuf = ctypes.create_string_buffer(80)
        got = wintypes.DWORD()
        if not k32.DeviceIoControl(h, FSCTL_QUERY_USN_JOURNAL, None, 0, jbuf, 80, ctypes.byref(got), None):
            raise FastIndexError(f"USN journal unavailable on {drive_letter}: "
                                 f"(error {ctypes.get_last_error()}); is it NTFS?")
        next_usn = struct.unpack_from("<q", jbuf, 16)[0]
        start = 0
        out = ctypes.create_string_buffer(1 << 20)
        n = 0
        while not (stop and stop.is_set()):
            inp = struct.pack("<Qqq", start, 0, next_usn)
            ok = k32.DeviceIoControl(h, FSCTL_ENUM_USN_DATA, inp, len(inp), out, len(out),
                                     ctypes.byref(got), None)
            if not ok:
                if ctypes.get_last_error() == ERROR_HANDLE_EOF:
                    return
                raise FastIndexError(f"MFT enumeration failed on {drive_letter}: "
                                     f"error {ctypes.get_last_error()}")
            start = struct.unpack_from("<Q", out, 0)[0]
            for rec in parse_records(out, got.value):
                n += 1
                yield rec
            if progress:
                progress(n, f"{drive_letter}: master file table")
    finally:
        k32.CloseHandle(h)


def fast_scan(db, root, excluder, include_hidden, scan_id, progress=None, stop=None):
    t0 = time.time()
    letter = os.path.splitdrive(root)[0][0]
    rows = build_rows(enumerate_volume(letter, stop, progress), root, excluder, include_hidden, scan_id)
    res = ScanResult()
    if stop and stop.is_set():
        res.cancelled = True
        return res
    conn = db.conn
    for i in range(0, len(rows), BATCH * 5):
        with conn:
            conn.executemany(UPSERT, rows[i:i + BATCH * 5])
    res.count = len(rows)
    res.seconds = time.time() - t0
    return res


def backfill_sizes(db, stop=None, progress=None, chunk=5000):
    """Fill real size / mtime for rows the MFT scan stored with size = -1. Returns rows fixed."""
    from .scanner import longpath
    conn = db.conn
    done = 0
    while not (stop and stop.is_set()):
        rows = conn.execute("SELECT id, path FROM files WHERE size < 0 LIMIT ?", (chunk,)).fetchall()
        if not rows:
            break
        upd = []
        for fid, path in rows:
            try:
                st = os.stat(longpath(path))
                upd.append((st.st_size, int(st.st_mtime), fid))
            except OSError:
                upd.append((0, 0, fid))  # gone or unreadable; stop retrying it
        with conn:
            conn.executemany("UPDATE files SET size=?, modified_at=CASE WHEN ?>0 THEN ? ELSE modified_at END "
                             "WHERE id=?", [(s, m, m, i) for s, m, i in upd])
        done += len(rows)
        if progress:
            progress(done, "reading file sizes")
    return done
