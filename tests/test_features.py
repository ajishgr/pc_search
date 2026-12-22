import os
import shutil
import struct
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from pcsearch import analysis, contentindex, fastindex, livewatch
from pcsearch.db import Database
from pcsearch.hotkey import parse_hotkey
from pcsearch.indexer import run_scan
from pcsearch.queryparse import parse, parse_size
from pcsearch.scanner import Excluder, Scanner
from pcsearch.search import Filters, SearchService


def touch(path, data=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.root = os.path.join(self.tmp, "data")
        self.db = Database(os.path.join(self.tmp, "idx", "t.db"))

    def tearDown(self):
        self.db.conn.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def scan(self):
        Scanner(self.db, [self.root]).run()
        svc = SearchService(self.db)
        svc.reload_files()
        return svc

    def names(self, svc, text, **fk):
        rows, *_ = svc.query("search", text, Filters(**fk))
        return sorted(r.name for r in rows)


class QueryParseTests(unittest.TestCase):
    def test_words_negation_quotes(self):
        pq = parse('tax "annual report" -draft')
        self.assertEqual(pq.words, ["tax", "annual report"])
        self.assertEqual(pq.neg, ["draft"])

    def test_operators(self):
        pq = parse("ext:pdf,docx size:>10mb modified:2026-03 dir:D:\\work drive:c,d is:file")
        self.assertEqual(pq.exts, {"pdf", "docx"})
        self.assertEqual(pq.min_size, 10 * (1 << 20) + 1)
        self.assertTrue(pq.since and pq.until and pq.until > pq.since)
        self.assertEqual(pq.dirs, ["d:\\work"])
        self.assertEqual(pq.drives, ("c:", "d:"))
        self.assertIs(pq.is_dir, False)
        self.assertEqual(parse("size:1mb..5mb").max_size, 5 << 20)
        self.assertEqual(parse("type:images").kind, "Images")

    def test_bad_operator_value_is_reported_not_raised(self):
        pq = parse("size:abc re:(")
        self.assertEqual(len(pq.errors), 2)

    def test_size_units(self):
        self.assertEqual(parse_size("1.5kb"), 1536)
        self.assertEqual(parse_size("2g"), 2 << 30)
        self.assertEqual(parse("modified:today").until, 0)


class SearchFeatureTests(Base):
    def setUp(self):
        super().setUp()
        touch(os.path.join(self.root, "docs", "Tax Return 2026.pdf"), b"p" * 3000)
        touch(os.path.join(self.root, "docs", "receipt scan.jpg"), b"j" * 10)
        touch(os.path.join(self.root, "docs", "draft report.docx"))
        touch(os.path.join(self.root, "work", "Report Final.docx"), b"d" * 5000)
        touch(os.path.join(self.root, "work", "invoice_2025.pdf"))
        self.svc = self.scan()

    def test_ext_size_exclude(self):
        self.assertEqual(self.names(self.svc, "ext:pdf"), ["Tax Return 2026.pdf", "invoice_2025.pdf"])
        self.assertEqual(self.names(self.svc, "ext:pdf size:>1kb"), ["Tax Return 2026.pdf"])
        self.assertEqual(self.names(self.svc, "report -draft"), ["Report Final.docx"])
        self.assertEqual(self.names(self.svc, "type:images"), ["receipt scan.jpg"])

    def test_modified(self):
        self.assertEqual(len(self.names(self.svc, "ext:pdf modified:today")), 2)
        self.assertEqual(self.names(self.svc, "ext:pdf modified:2001"), [])

    def test_dir_and_is(self):
        self.assertEqual(self.names(self.svc, "ext:docx dir:work"), ["Report Final.docx"])
        self.assertEqual(self.names(self.svc, "is:folder"), ["data", "docs", "work"][1:])
        self.assertEqual(self.names(self.svc, "ext:docx dir:" + os.path.join(self.root, "docs")),
                         ["draft report.docx"])

    def test_wildcard_and_regex(self):
        self.assertEqual(self.names(self.svc, "*.docx"), ["Report Final.docx", "draft report.docx"])
        self.assertEqual(self.names(self.svc, "invoice_*"), ["invoice_2025.pdf"])
        self.assertEqual(self.names(self.svc, r"re:^tax.*\d{4}\.pdf$"), ["Tax Return 2026.pdf"])

    def test_fuzzy_fallback(self):
        rows, total, note = self.svc.query("search", "reciept", Filters())  # transposed letters
        self.assertEqual([r.name for r in rows], ["receipt scan.jpg"])
        self.assertIn("approximate", note)
        rows, *_ = self.svc.query("search", "recpt", Filters())              # dropped letters
        self.assertEqual([r.name for r in rows], ["receipt scan.jpg"])
        rows, *_ = self.svc.query("search", "zzzqq", Filters())
        self.assertEqual(rows, [])
        # exact matches suppress the approximate ones
        rows, _t, note = self.svc.query("search", "report", Filters())
        self.assertEqual(note, "")

    def test_open_history_boosts_within_a_tier(self):
        touch(os.path.join(self.root, "x", "alpha one.txt"))
        touch(os.path.join(self.root, "x", "alpha two.txt"))
        svc = self.scan()
        rows, *_ = svc.query("search", "alpha", Filters())
        other = rows[-1].path
        for _ in range(5):
            self.db.record_open(other)
        svc.reload_meta()
        rows, *_ = svc.query("search", "alpha", Filters())
        self.assertEqual(rows[0].path, other)

    def test_apply_changes_incremental(self):
        from pcsearch.search import stat_record
        newp = os.path.join(self.root, "docs", "brand new.txt")
        touch(newp)
        self.svc.apply_changes([stat_record(newp)], [os.path.join(self.root, "work")])
        self.assertEqual(self.names(self.svc, "brand new"), ["brand new.txt"])
        self.assertEqual(self.names(self.svc, "invoice"), [])

    def test_saved_searches(self):
        self.db.save_search("big pdfs", {"text": "ext:pdf", "mode": 0})
        self.assertEqual(self.db.all_saved()["big pdfs"]["text"], "ext:pdf")
        self.db.delete_saved("big pdfs")
        self.assertEqual(self.db.all_saved(), {})


class ContentTests(Base):
    def test_content_search(self):
        touch(os.path.join(self.root, "n", "a.txt"), b"The quick brown fox jumps")
        touch(os.path.join(self.root, "n", "b.txt"), b"nothing to see")
        touch(os.path.join(self.root, "n", "c.bin"), b"fox\0binary")
        touch(os.path.join(self.root, "other", "d.txt"), b"fox outside the chosen folders")
        svc = self.scan()
        n, removed = contentindex.index_contents(self.db, [os.path.join(self.root, "n")], ["txt", "bin"])
        self.assertEqual((n, removed), (2, 0))  # binary skipped, other folder untouched
        self.assertEqual(self.names(svc, "content:fox"), ["a.txt"])
        self.assertEqual(self.names(svc, "content:qui"), ["a.txt"])  # prefix
        self.assertEqual(self.names(svc, 'content:"brown fox" ext:txt'), ["a.txt"])
        # re-index is incremental, and removal is noticed
        n, removed = contentindex.index_contents(self.db, [os.path.join(self.root, "n")], ["txt"])
        self.assertEqual(n, 0)
        os.remove(os.path.join(self.root, "n", "a.txt"))
        Scanner(self.db, [self.root]).run()
        n, removed = contentindex.index_contents(self.db, [os.path.join(self.root, "n")], ["txt"])
        self.assertEqual(removed, 1)
        self.assertEqual(contentindex.search(self.db, "fox"), [])


class AnalysisTests(Base):
    def test_duplicates(self):
        touch(os.path.join(self.root, "a", "one.bin"), b"A" * 100000)
        touch(os.path.join(self.root, "b", "copy.bin"), b"A" * 100000)
        touch(os.path.join(self.root, "b", "diff.bin"), b"A" * 99999 + b"B")  # same size, same head
        touch(os.path.join(self.root, "b", "small.bin"), b"s" * 10)
        touch(os.path.join(self.root, "c", "small2.bin"), b"s" * 10)
        svc = self.scan()
        groups = analysis.find_duplicates(svc.records(), min_size=1000)
        self.assertEqual(len(groups), 1)
        self.assertEqual({os.path.basename(p) for p in groups[0][1]}, {"one.bin", "copy.bin"})
        groups = analysis.find_duplicates(svc.records(), min_size=1)
        self.assertEqual(len(groups), 2)

    def test_folder_totals(self):
        touch(os.path.join(self.root, "a", "x.bin"), b"1" * 100)
        touch(os.path.join(self.root, "a", "deep", "y.bin"), b"1" * 50)
        svc = self.scan()
        t = analysis.folder_totals(svc.records())
        self.assertEqual(t[os.path.join(self.root, "a")], 150)
        self.assertEqual(t[os.path.join(self.root, "a", "deep")], 50)
        kids = analysis.children_map(t)
        self.assertIn(os.path.join(self.root, "a"), kids[self.root])


class ScannerFeatureTests(Base):
    def test_long_paths(self):
        deep = self.root
        for i in range(12):
            deep = os.path.join(deep, "folder_number_%02d_with_a_long_name" % i)
        self.assertGreater(len(deep), 300)
        os.makedirs("\\\\?\\" + deep)
        with open("\\\\?\\" + os.path.join(deep, "found me.txt"), "wb") as f:
            f.write(b"x")
        svc = self.scan()
        rows, *_ = svc.query("search", "found me", Filters())
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].path, os.path.join(deep, "found me.txt"))
        self.assertFalse(rows[0].path.startswith("\\\\?\\"))

    def test_excluder_path_excluded(self):
        ex = Excluder([r"C:\Windows", "AppData", "*.cache"])
        self.assertTrue(ex.path_excluded(r"C:\Windows\System32\x.dll"))
        self.assertTrue(ex.path_excluded(r"C:\Users\me\AppData\Local\x"))
        self.assertTrue(ex.path_excluded(r"D:\stuff\a.cache\x"))
        self.assertFalse(ex.path_excluded(r"C:\Users\me\Documents\x"))

    def test_fast_requested_without_admin_falls_back(self):
        touch(os.path.join(self.root, "f.txt"))
        res = run_scan(self.db, [self.root], [], fast=True)
        self.assertEqual(res.count, 1)
        if not fastindex.is_admin():
            self.assertTrue(res.notes)


class FastIndexTests(unittest.TestCase):
    def test_build_rows_paths_and_filters(self):
        R = 5  # root directory record
        d = 0x10
        ts = 116444736000000000 + 10_000_000 * 1_700_000_000
        entries = [
            (100, R, ts, d, "Users"),
            (101, 100, ts, d, "me"),
            (102, 101, ts, 0x20, "report.txt"),
            (103, R, ts, d, "Windows"),
            (104, 103, ts, 0x20, "notepad.exe"),
            (105, R, ts, 0x20 | 0x2, "hidden.txt"),
            (106, R, ts, d | 0x2, "HiddenDir"),
            (107, 106, ts, 0x20, "inside.txt"),
            (108, 999, ts, 0x20, "orphan.txt"),         # parent unknown
            (109, R, ts, 0x20, "$MFT"),                 # metadata
            (R, R, ts, d, "."),                         # root points at itself
        ]
        rows = fastindex.build_rows(entries, "C:\\", Excluder([r"C:\Windows"]), False, 7)
        paths = {r[0]: r for r in rows}
        self.assertEqual(set(paths), {r"C:\Users", r"C:\Users\me", r"C:\Users\me\report.txt"})
        f = paths[r"C:\Users\me\report.txt"]
        self.assertEqual((f[1], f[2], f[3], f[4], f[5], f[6]), ("report.txt", "txt", 0, -1, 1_700_000_000, 7))
        self.assertEqual(paths[r"C:\Users"][3:5], (1, 0))
        rows = fastindex.build_rows(entries, "C:\\", Excluder([]), True, 7)
        self.assertIn(r"C:\HiddenDir\inside.txt", {r[0] for r in rows})
        self.assertIn(r"C:\hidden.txt", {r[0] for r in rows})

    def test_parse_records(self):
        def rec(frn, parent, attrs, name):
            nm = name.encode("utf-16-le")
            body = struct.pack("<IHHQQqqIIIIHH", 0, 2, 0, frn, parent, 0, 123, 0, 0, 0, attrs, len(nm), 60)
            body += nm
            body += b"\0" * (-len(body) % 8)
            return struct.pack("<I", len(body)) + body[4:]
        buf = struct.pack("<Q", 0) + rec(10, 5, 0x20, "a.txt") + rec(11, 5, 0x10, "dir\u00e9")
        out = list(fastindex.parse_records(buf, len(buf)))
        self.assertEqual([(o[0], o[1], o[3], o[4]) for o in out],
                         [(10, 5, 0x20, "a.txt"), (11, 5, 0x10, "dir\u00e9")])

    def test_backfill(self):
        tmp = tempfile.mkdtemp()
        try:
            db = Database(os.path.join(tmp, "i.db"))
            p = os.path.join(tmp, "x.bin")
            touch(p, b"z" * 77)
            with db.conn:
                db.conn.execute("INSERT INTO files(path,name,extension,is_folder,size,modified_at,last_seen_at) "
                                "VALUES(?,?,?,?,?,?,?)", (p, "x.bin", "bin", 0, -1, 0, 1))
            self.assertEqual(fastindex.backfill_sizes(db), 1)
            self.assertEqual(db.get_file(p)[4], 77)
            db.conn.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class LiveTests(Base):
    def make(self):
        touch(os.path.join(self.root, "start.txt"))
        svc = self.scan()
        events = []
        live = livewatch.LiveIndexer(self.db, svc, lambda a, d: events.append((a, d)))
        return svc, live, events

    def test_process_create_modify_delete_move(self):
        svc, live, _ = self.make()
        live.excluder = Excluder()
        new = os.path.join(self.root, "newdir", "inner", "doc.txt")
        touch(new)
        live.process({os.path.join(self.root, "newdir")})
        self.assertEqual(self.names(svc, "doc.txt"), ["doc.txt"])  # subtree of a new folder indexed
        self.assertIsNotNone(self.db.get_file(new))
        shutil.rmtree(os.path.join(self.root, "newdir"))
        live.process({os.path.join(self.root, "newdir")})
        self.assertEqual(self.names(svc, "doc.txt"), [])
        self.assertIsNone(self.db.get_file(new))
        self.assertEqual(self.names(svc, "start.txt"), ["start.txt"])

    @unittest.skipUnless(livewatch.AVAILABLE, "watchdog not installed")
    def test_real_watcher(self):
        svc, live, events = self.make()
        old = livewatch.SETTLE
        livewatch.SETTLE = 0.3
        try:
            self.assertTrue(live.start([self.root], [], False))
            time.sleep(0.5)
            touch(os.path.join(self.root, "created.live"))
            deadline = time.time() + 8
            while time.time() < deadline and not self.names(svc, "created.live"):
                time.sleep(0.2)
            self.assertEqual(self.names(svc, "created.live"), ["created.live"])
            os.remove(os.path.join(self.root, "created.live"))
            deadline = time.time() + 8
            while time.time() < deadline and self.names(svc, "created.live"):
                time.sleep(0.2)
            self.assertEqual(self.names(svc, "created.live"), [])
        finally:
            livewatch.SETTLE = old
            live.stop()


class HotkeyTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse_hotkey("Ctrl+Alt+Space"), (0x3, 0x20))
        self.assertEqual(parse_hotkey("win+shift+f"), (0xC, ord("F")))
        self.assertEqual(parse_hotkey("Ctrl+F9"), (0x2, 0x78))
        for bad in ("Space", "Ctrl+", "Ctrl+Banana"):
            with self.assertRaises(ValueError):
                parse_hotkey(bad)


if __name__ == "__main__":
    unittest.main()
