import ctypes
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from pcsearch.db import Database
from pcsearch.scanner import Scanner
from pcsearch.search import Filters, SearchService


def touch(path, data=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.root = os.path.join(self.tmp, "data")
        touch(os.path.join(self.root, "docs", "Tax Return 2026.pdf"))
        touch(os.path.join(self.root, "docs", "notes.txt"))
        touch(os.path.join(self.root, "pics", "holiday.jpg", ), b"x" * 2048)
        touch(os.path.join(self.root, "déjà vu", "café menu.txt"))
        touch(os.path.join(self.root, "node_modules", "junk.js"))
        touch(os.path.join(self.root, "skipme", "secret.txt"))
        hidden = os.path.join(self.root, "hidden.txt")
        touch(hidden)
        ctypes.windll.kernel32.SetFileAttributesW(hidden, 0x2)
        self.db = Database(os.path.join(self.tmp, "idx", "t.db"))

    def tearDown(self):
        self.db.conn.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def scan(self, **kw):
        kw.setdefault("excludes", ["node_modules", os.path.join(self.root, "skipme")])
        res = Scanner(self.db, [self.root], **kw).run()
        svc = SearchService(self.db)
        svc.reload_files()
        return res, svc

    def names(self, svc, text, **fk):
        rows, *_ = svc.query("search", text, Filters(**fk))
        return [r.name for r in rows]

    def test_scan_exclusions_and_hidden(self):
        res, svc = self.scan()
        self.assertFalse(res.cancelled)
        all_names = {r.name for r in svc._records}
        self.assertNotIn("junk.js", all_names)
        self.assertNotIn("secret.txt", all_names)
        self.assertNotIn("hidden.txt", all_names)
        self.assertIn("notes.txt", all_names)
        _, svc2 = self.scan(include_hidden=True)
        self.assertIn("hidden.txt", {r.name for r in svc2._records})

    def test_multiword_any_order_and_unicode(self):
        _, svc = self.scan()
        self.assertEqual(self.names(svc, "2026 tax pdf"), ["Tax Return 2026.pdf"])
        self.assertEqual(self.names(svc, "CAFÉ"), ["café menu.txt"])
        self.assertEqual(self.names(svc, "nothing-here"), [])

    def test_path_match_and_ranking(self):
        _, svc = self.scan()
        names = self.names(svc, "docs")
        self.assertEqual(names[0], "docs")  # exact folder name beats files inside it
        self.assertIn("notes.txt", names)

    def test_filters(self):
        _, svc = self.scan()
        self.assertEqual(self.names(svc, "holiday", kind="Images"), ["holiday.jpg"])
        self.assertEqual(self.names(svc, "holiday", kind="Documents"), [])
        self.assertEqual(self.names(svc, "docs", scope="folders"), ["docs"])
        self.assertNotIn("docs", self.names(svc, "docs", scope="files"))
        self.assertEqual(self.names(svc, "holiday", min_size=1000), ["holiday.jpg"])
        self.assertEqual(self.names(svc, "notes", min_size=1000), [])

    def test_incremental_rescan(self):
        self.scan()
        os.remove(os.path.join(self.root, "docs", "notes.txt"))
        touch(os.path.join(self.root, "docs", "new file.txt"))
        _, svc = self.scan()
        names = {r.name for r in svc._records}
        self.assertNotIn("notes.txt", names)
        self.assertIn("new file.txt", names)

    def test_hints_pins_and_relink(self):
        _, svc = self.scan()
        target = os.path.join(self.root, "docs", "notes.txt")
        self.db.set_hint(target, "thesis draft", "chapter two")
        self.db.add_pin(target)
        svc.reload_meta()
        self.assertEqual(self.names(svc, "thesis"), ["notes.txt"])
        self.assertEqual(self.names(svc, "chapter notes"), ["notes.txt"])
        rows, *_ = svc.query("pinned", "", Filters())
        self.assertEqual([r.name for r in rows], ["notes.txt"])
        rows, *_ = svc.query("hints", "", Filters())
        self.assertFalse(rows[0].missing)

        os.remove(target)
        rows, *_ = svc.query("hints", "", Filters())
        self.assertTrue(rows[0].missing)
        newp = os.path.join(self.root, "docs", "moved.txt")
        touch(newp)
        self.db.relink(target, newp)
        svc.reload_meta()
        rows, *_ = svc.query("hints", "", Filters())
        self.assertEqual(rows[0].path, newp)
        self.assertFalse(rows[0].missing)

    def test_drive_filter(self):
        _, svc = self.scan()
        d = os.path.splitdrive(self.root)[0].lower()
        self.assertEqual(self.names(svc, "holiday", drives=(d,)), ["holiday.jpg"])
        self.assertEqual(self.names(svc, "holiday", drives=("zz:",)), [])
        self.assertEqual(self.names(svc, "holiday", drives=("zz:", d)), ["holiday.jpg"])

    def test_recent(self):
        _, svc = self.scan()
        rows, total, _ = svc.query("recent", "", Filters(scope="files"), recent_days=1)
        self.assertGreaterEqual(total, 4)
        self.assertTrue(all(not r.is_dir for r in rows))

    def test_stop(self):
        import threading
        ev = threading.Event()
        ev.set()
        res = Scanner(self.db, [self.root], stop=ev).run()
        self.assertTrue(res.cancelled)


if __name__ == "__main__":
    unittest.main()
