"""Updates without the network: checksums, versions, and the real swap helper of this system."""
import hashlib, io, json, sqlite3, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from unittest.mock import patch
import updater
from app import self_test

ROOT = Path(__file__).resolve().parent.parent


class Reply(io.BytesIO):
    headers = {}


class UpdaterTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()

    def release(self, tag, prefix=f"https://github.com/{updater.REPO}/releases/download/"):
        body = {"tag_name": tag, "body": "notes", "assets": [{"name": n, "browser_download_url": prefix + n} for n in (updater.ASSET, "SHA256SUMS.txt")]}
        return patch("updater.fetch", lambda *a, **k: Reply(json.dumps(body).encode()))

    def test_versions(self):
        with patch("updater.VERSION", "1.9.0"):
            for tag, newer in (("v1.10.0", True), ("v1.9.0", False), ("v1.8.9", False)):
                with self.release(tag):
                    self.assertEqual(updater.latest()["newer"], newer)
        with self.release("v9.0.0", "https://example.com/"), self.assertRaises(updater.UpdateError):
            updater.latest()

    def test_damaged_download_is_refused(self):
        for data, good in ((b"app", True), (b"damaged", False)):
            sums = f"{hashlib.sha256(b'app').hexdigest()}  {updater.ASSET}\n".encode()
            with patch("updater.fetch", lambda url, *a: Reply(sums if url == "s" else data)):
                if good:
                    self.assertEqual(updater.download({"url": "u", "sums": "s"}, self.dir / "u").read_bytes(), b"app")
                else:
                    self.assertRaises(updater.UpdateError, updater.download, {"url": "u", "sums": "s"}, self.dir / "u")

    def test_backups_are_complete_and_limited(self):
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE t AS SELECT 7 AS x")
        db.commit()
        for i in range(7):
            (self.dir / f"quiz-2020010{i}-000000-v1.db").write_text("")
        copy = sqlite3.connect(updater.backup(db, self.dir))
        self.assertEqual(copy.execute("SELECT x FROM t").fetchone(), (7,))
        copy.close()
        db.close()
        self.assertEqual(len(list(self.dir.glob("quiz-*.db"))), 5)

    def test_failed_backup_leaves_nothing_behind(self):
        (self.dir / "broken.db").write_text("this is not a database at all")
        db = sqlite3.connect(self.dir / "broken.db")
        self.assertRaises(sqlite3.Error, updater.backup, db, self.dir / "backups")
        db.close()
        self.assertEqual(list((self.dir / "backups").iterdir()), [])

    def app(self, name, text):
        path = self.dir / name
        path.mkdir(parents=True)
        (path / "which").write_text(text)
        return path

    def test_swap_waits_for_the_app_to_close_and_keeps_the_old_one(self):
        old, new, data = self.app("my apps/AnnaTeach", "old"), self.app("new/AnnaTeach", "new"), self.dir / "data"
        running = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(2)"])
        helper = updater.replace_after_exit(old, new, data, running.pid, start=False)
        time.sleep(.7)
        self.assertEqual((old / "which").read_text(), "old")
        running.wait()
        helper.wait(60)
        kept = old.with_name("AnnaTeach.previous") if updater.WINDOWS else data / "previous.noindex/AnnaTeach"
        self.assertEqual(((old / "which").read_text(), (kept / "which").read_text()), ("new", "old"))

    def test_the_kept_copy_is_never_replaced_by_itself(self):
        app = self.app("previous.noindex/AnnaTeach", "kept")
        exe = app / "AnnaTeach.exe" if updater.WINDOWS else app / "Contents/MacOS/AnnaTeach"
        with patch.object(sys, "executable", str(exe)), patch.object(sys, "frozen", True, create=True), self.assertRaises(updater.UpdateError):
            updater.installed_app()

    def test_old_app_returns_if_the_new_one_is_missing(self):
        old = self.app("AnnaTeach", "old")
        done = subprocess.Popen([sys.executable, "-c", ""])
        done.wait()
        updater.replace_after_exit(old, self.dir / "missing", self.dir / "data", done.pid, start=False).wait(60)
        self.assertEqual((old / "which").read_text(), "old")

    def test_this_version_starts_and_the_public_help_is_current(self):
        self_test()
        sys.path.insert(0, str(ROOT / "tools"))
        from make_docs import page
        self.assertEqual((ROOT / "docs" / "index.html").read_text("utf-8"), page())


if __name__ == "__main__":
    unittest.main()
