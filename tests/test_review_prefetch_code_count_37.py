"""Review items C451-C461 for count.py. Offline, standard library only.

C459 is a structural guard: one eligibility rule must serve build and report, so the test swaps the rule and
expects both to follow. The rest are behavioural.
"""
import contextlib
import errno
import importlib.util
import io
import os
from pathlib import Path
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

scripts = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts"
sys.path.insert(0, str(scripts))
spec = importlib.util.spec_from_file_location("count", scripts / "count.py")
count = importlib.util.module_from_spec(spec)
spec.loader.exec_module(count)


def run(*argv):
    """(exit code or None, standard output, standard error) of one count.py call."""
    out, err = io.StringIO(), io.StringIO()
    code = None
    with patch.object(sys, "argv", ["count.py", *argv]), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            count.main()
        except SystemExit as stop:
            code = stop.code
    return code, out.getvalue(), err.getvalue()


def no_hard_links(src, dst):
    raise OSError(errno.EPERM, "this file system has no hard links")


class Review(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root, self.index = Path(self.tmp.name, "tree"), Path(self.tmp.name, "index")
        for rel, body in {"a/one.txt": "same words here", "b/copy.txt": "same words here", "b/other.txt": "different text!"}.items():
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body, encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    # C451
    def test_c451_without_hard_links_a_lost_race_accepts_its_own_marker(self):
        def link(src, dst):
            Path(dst).write_bytes(Path(src).read_bytes())      # the other first build of the same root wins here
            no_hard_links(src, dst)
        with patch.object(count.os, "link", link):
            try:
                count.bind_root(self.root, self.index)
            except FileExistsError as exc:
                self.fail(f"the marker is this root's own, yet the build got a raw FileExistsError: {exc}")
        self.assertEqual(len((self.index / "ROOT.sha256").read_bytes()), 65)

    def test_c451_without_hard_links_a_lost_race_to_another_root_is_refused(self):
        def link(src, dst):
            Path(dst).write_bytes(b"0" * 64 + b"\n")
            no_hard_links(src, dst)
        with patch.object(count.os, "link", link), self.assertRaisesRegex(ValueError, "another root"):
            count.bind_root(self.root, self.index)

    def test_c451_without_hard_links_a_failed_write_leaves_no_marker(self):
        real = Path.open

        class Full:
            def __init__(self, fh):
                self.fh = fh

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self.fh.close()

            def write(self, data):
                raise OSError(errno.ENOSPC, "No space left on device")

        def opener(path, mode="r", *args, **kwargs):
            fh = real(path, mode, *args, **kwargs)
            return Full(fh) if path.name == "ROOT.sha256" and "x" in mode else fh
        with patch.object(count.os, "link", no_hard_links), patch.object(Path, "open", opener), self.assertRaises(OSError):
            count.bind_root(self.root, self.index)
        self.assertFalse((self.index / "ROOT.sha256").exists(), "an empty marker refuses every later build")
        count.bind_root(self.root, self.index)                 # the next build is not refused

    # C452
    @unittest.skipUnless(os.name == "nt", "the stale folder listing is NTFS behaviour")
    def test_c452_the_other_name_of_a_rewritten_hard_link_gets_its_new_size(self):
        first, second = self.root / "a" / "first.bin", self.root / "a" / "second.bin"
        first.write_bytes(b"x" * 10)
        try:
            os.link(first, second)
        except OSError as exc:
            self.skipTest(f"no hard links here: {exc}")
        count.walk(str(self.root))
        first.write_bytes(b"y" * 5000)                         # NTFS leaves second.bin's listing at 10 bytes
        seen = {f[0]: f[1:3] for f in count.walk(str(self.root))}
        real = os.stat(second)                                 # after the walk: opening the name is what refreshes its listing
        self.assertEqual(seen["a/second.bin"], (5000, real.st_mtime_ns))
        self.assertEqual(seen["a/first.bin"], (5000, real.st_mtime_ns))

    # C453
    def test_c453_a_file_that_became_a_pipe_since_the_walk_is_not_opened(self):
        path = self.root / "a" / "one.txt"
        self.assertTrue(count.file_hash(str(path)))
        pipe = SimpleNamespace(st_mode=stat.S_IFIFO | 0o644, st_file_attributes=0, st_flags=0)
        opened = []

        def spy(file, *args, **kwargs):
            opened.append(file)
            return open(file, *args, **kwargs)
        with patch.object(count.os, "lstat", return_value=pipe), patch.object(count, "open", spy, create=True):
            self.assertIsNone(count.file_hash(str(path)))
        self.assertEqual(opened, [])

    def test_c453_a_file_that_became_a_link_since_the_walk_is_not_followed(self):
        outside = Path(self.tmp.name, "outside.txt")
        outside.write_text("not under ROOT", encoding="utf-8")
        path = self.root / "a" / "one.txt"
        path.unlink()
        try:
            os.symlink(outside, path)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"this user may not make links: {exc}")
        self.assertIsNone(count.file_hash(str(path)))

    # C454
    @unittest.skipUnless(os.name == "nt", "only Windows refuses to replace an open file, and only there is it tried again")
    def test_c454_a_table_held_open_for_a_moment_does_not_end_the_build(self):
        real, refused, naps = os.replace, [], []

        def replace(src, dst):
            if refused.count(Path(dst).name) < 2:              # a scanner has each table open for two tries
                refused.append(Path(dst).name)
                raise PermissionError(13, "The process cannot access the file because it is being used by another process")
            return real(src, dst)
        with patch.object(count.os, "replace", replace), patch.object(count.time, "sleep", naps.append):
            code, out, err = run("build", str(self.root), str(self.index), "--threads", "1")
        self.assertEqual((code, err), (None, ""))
        self.assertEqual(sorted(refused), ["files.tsv"] * 2 + ["hashes.tsv"] * 2)
        self.assertEqual(len(count.read_hashes(self.index / "hashes.tsv")), 3)
        self.assertEqual(list(self.index.glob("*.tmp")), [])

    def test_c454_a_lasting_refusal_is_still_an_error(self):
        def replace(src, dst):
            raise PermissionError(13, "Access is denied")
        with patch.object(count.os, "replace", replace), patch.object(count.time, "sleep", lambda s: None):
            code, out, err = run("build", str(self.root), str(self.index), "--threads", "1")
        self.assertEqual(code, 2)
        self.assertIn("Access is denied", err)

    # C457 and C461
    def test_c457_a_bad_threads_value_is_refused_before_the_walk(self):
        for value in ("0", "-1", "fast", "1.5"):
            with self.subTest(value=value):
                code, out, err = run("build", str(self.root), str(self.index), "--threads", value)
                self.assertEqual(code, 2)
                self.assertIn("--threads", err)
                self.assertNotIn("count:", out)
                self.assertFalse((self.index / "files.tsv").exists(), "the whole tree was counted first")

    def test_c457_auto_and_whole_numbers_still_build(self):
        for value in ("auto", "1", "3"):
            with self.subTest(value=value):
                code, out, err = run("build", str(self.root), str(self.index), "--threads", value)
                self.assertEqual((code, err), (None, ""))
        self.assertEqual(len(count.read_hashes(self.index / "hashes.tsv")), 3)

    def test_c461_negative_seconds_is_refused_before_the_walk(self):
        code, out, err = run("build", str(self.root), str(self.index), "--seconds", "-5")
        self.assertEqual(code, 2)
        self.assertIn("--seconds", err)
        self.assertNotIn("stopped at -5s", out)
        self.assertFalse((self.index / "files.tsv").exists())
        self.assertEqual(run("build", str(self.root), str(self.index), "--seconds", "0", "--threads", "1")[0], None)

    # C459
    def test_c459_build_and_report_share_one_rule_for_what_is_hashed(self):
        with patch.object(count, "file_hash", return_value=None):          # nothing can be read: three hashes stay pending
            code, out, err = run("build", str(self.root), str(self.index), "--threads", "1")
        self.assertIn("to do 3 ", out)
        self.assertIn("still to hash: 3", run("report", str(self.index))[1])
        rule = lambda f: f[0].startswith("a/")                            # the next change to the rule, made in one place
        with patch.object(count, "eligible", rule, create=True), patch.object(count, "file_hash", return_value=None):
            built = run("build", str(self.root), str(self.index), "--threads", "1")[1]
            told = run("report", str(self.index))[1]
        self.assertIn("to do 0 ", built)                                   # a/one.txt now has no size match
        self.assertIn("still to hash: 0", told)
        self.assertNotIn("unverified", told)

    # C460
    def test_c460_a_failed_report_write_keeps_the_earlier_report(self):
        self.assertEqual(run("build", str(self.root), str(self.index), "--threads", "1")[0], None)
        self.assertEqual(run("report", str(self.index))[0], None)
        before = (self.index / "report.json").read_bytes()
        self.assertTrue(before.startswith(b"{") and before.endswith(b"}"))

        def full_disk(path, data, *args, **kwargs):
            path.write_bytes(data[:len(data) // 2].encode("utf-8"))
            raise OSError(errno.ENOSPC, "No space left on device")
        with patch.object(Path, "write_text", full_disk):
            code, out, err = run("report", str(self.index))
        self.assertEqual(code, 2)
        self.assertIn("No space left", err)
        self.assertEqual((self.index / "report.json").read_bytes(), before)
        self.assertEqual(list(self.index.glob("*.tmp")), [])

    def test_c460_a_report_still_writes_the_table(self):
        run("build", str(self.root), str(self.index), "--threads", "1")
        self.assertEqual(run("report", str(self.index), "--depth", "1")[0], None)
        import json
        self.assertEqual(set(json.loads((self.index / "report.json").read_bytes())), {"a", "b"})
        self.assertEqual(list(self.index.glob("*.tmp")), [])

    @unittest.skipUnless(os.name == "nt", "only Windows lists a file it does not open by name")
    def test_a_file_whose_name_windows_does_not_open_is_still_counted(self):
        names = [r for r, *_ in count.walk(str(self.root))]
        with patch.object(count.os, "stat", side_effect=FileNotFoundError(2, "The system cannot find the path")):
            self.assertEqual([r for r, *_ in count.walk(str(self.root))], names)
        self.assertTrue(names)


if __name__ == "__main__":
    unittest.main()
