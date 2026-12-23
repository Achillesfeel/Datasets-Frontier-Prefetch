"""Offline tests for count.py: the tokenless index. Standard library only."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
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
    out = io.StringIO()
    old = sys.argv
    sys.argv = ["count.py", *argv]
    try:
        with contextlib.redirect_stdout(out):
            count.main()
    finally:
        sys.argv = old
    return out.getvalue()


class Count(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root, self.index = Path(self.tmp.name, "tree"), Path(self.tmp.name, "index")
        for rel, body in {"a/one.txt": "same words here", "b/copy.txt": "same words here", "b/other.txt": "different text!", "b/alone.md": "x",
                          "a/.env": "KEY=hunter2 pad", "c/credentials/k.txt": "same words here"}.items():
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body, encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_only_possible_copies_are_hashed_and_secrets_never(self):
        out = run("build", str(self.root), str(self.index), "--threads", "2")
        hashed = (self.index / "hashes.tsv").read_text(encoding="utf-8")
        self.assertIn("a/one.txt", hashed)
        self.assertIn("b/copy.txt", hashed)
        self.assertIn("b/other.txt", hashed)        # same size as the pair, so it had to be read to rule it out
        self.assertNotIn("alone.md", hashed)        # a size of its own: never opened
        self.assertNotIn(".env", hashed)
        self.assertNotIn("credentials", hashed)
        self.assertIn("secrets counted, never opened: 2", out)

    def test_report_finds_the_copy_without_claiming_uniqueness(self):
        run("build", str(self.root), str(self.index), "--threads", "2")
        out = run("report", str(self.index), "--depth", "1")
        self.assertIn("extra copies: 1 files", out)
        self.assertIn("no known copy MB", out)
        self.assertNotIn("nowhere else", out)
        self.assertIn("Unchecked files: 3", out)
        self.assertIn("line breaks", out)
        self.assertIn("pending hashes (0)", out)
        files, hashes = count.load(str(self.index))
        self.assertEqual(hashes["a/one.txt"][2], hashes["b/copy.txt"][2])
        self.assertNotEqual(hashes["a/one.txt"][2], hashes["b/other.txt"][2])

    def test_a_second_build_hashes_nothing_again(self):
        run("build", str(self.root), str(self.index), "--threads", "2")
        before = (self.index / "hashes.tsv").read_text(encoding="utf-8")
        out = run("build", str(self.root), str(self.index), "--threads", "2")
        self.assertIn("to do 0", out)
        self.assertEqual(before, (self.index / "hashes.tsv").read_text(encoding="utf-8"))

    def test_a_changed_file_is_hashed_again(self):
        run("build", str(self.root), str(self.index), "--threads", "2")
        p = self.root / "b/copy.txt"
        p.write_text("same words HERE", encoding="utf-8")
        os.utime(p, ns=(p.stat().st_atime_ns, p.stat().st_mtime_ns + 5_000_000_000))
        out = run("build", str(self.root), str(self.index), "--threads", "2")
        self.assertIn("to do 1", out)

    def assert_refuses_build(self, root, index):
        def snapshot():
            return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in index.iterdir()}
        before = snapshot()
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors), self.assertRaises(SystemExit) as exc:
            run("build", str(root), str(index))
        self.assertEqual(exc.exception.code, 2)
        self.assertIn("new index", errors.getvalue())
        self.assertEqual(before, snapshot())

    def test_resolved_root_only_and_no_absolute_names(self):
        run("build", str(self.root), str(self.index))
        run("report", str(self.index))
        marker = (self.index / "ROOT.sha256").read_bytes()
        self.assertRegex(marker, rb"^[a-f0-9]{64}\n$")
        # The temp folder's own name: the root itself is stored with / and doubled \\ in JSON, never as Windows writes it.
        own = os.fsencode(Path(self.tmp.name).name)
        for p in self.index.iterdir():
            self.assertNotIn(own, p.read_bytes(), p.name)
        self.assertEqual(count.bind_root(self.root / "a/..", self.index, create=False), self.root.resolve())
        other = self.root.parent / "second"
        other.mkdir()
        self.assert_refuses_build(other, self.index)

    def test_old_tables_report_but_never_auto_bind(self):
        for name in count.COUNT_TABLES:
            with self.subTest(name=name):
                dest = self.index / ("old-" + name)
                dest.mkdir(parents=True)
                (dest / name).write_bytes(b"10\t123\t0\told.txt\n")
                self.assert_refuses_build(self.root, dest)
                if name == "files.tsv":
                    self.assertRegex(run("report", str(dest)), r"(?m)^\. +1 ")
                    self.assertFalse((dest / "ROOT.sha256").exists())

    def test_binding_check_is_read_only_and_respects_other_index_patterns(self):
        with self.assertRaisesRegex(ValueError, "new index"):
            count.bind_root(self.root, self.index, create=False)
        self.assertFalse(self.index.exists())
        self.index.mkdir()
        (self.index / "vectors-00001.npy").touch()
        with self.assertRaisesRegex(ValueError, "new index"):
            count.bind_root(self.root, self.index, ("vectors-*.npy",))
        self.assertFalse((self.index / "ROOT.sha256").exists())

    def test_stopped_and_failed_hashes_remain_pending(self):
        real = count.walk

        def walk(*args, **kwargs):                 # STOP appears while the build runs: one from before is cleared
            found = real(*args, **kwargs)
            (self.index / "STOP").touch()
            return found
        with patch.object(count, "walk", walk), patch.object(count, "file_hash") as hash_file:
            self.assertIn("pending hashes: 3", run("build", str(self.root), str(self.index)))
            hash_file.assert_not_called()
        self.assertIn("still to hash: 3", run("report", str(self.index)))
        (self.index / "STOP").unlink()
        with patch.object(count, "file_hash", return_value=None):
            result = run("build", str(self.root), str(self.index))
            self.assertIn("hashed 0 files", result)
            self.assertIn("pending hashes: 3", result)
        self.assertIn("to do 3", run("build", str(self.root), str(self.index)))

    def test_tsv_round_trip_for_undecodable_bytes_tabs_and_literal_escapes(self):
        # Simulate POSIX names even on Windows. These reach both TSV writers and readers.
        folders = ["bad-\udcff", "column\tbreak", r"bad-\udcff", "café"]
        names = [f"{folder}/f" for folder in folders]
        records = [(name, 5, 42, False) for name in names]
        with patch.object(count, "walk", return_value=records), patch.object(count, "file_hash", return_value="abc"):
            run("build", str(self.root), str(self.index))
            self.assertIn("to do 0", run("build", str(self.root), str(self.index)))
        for path in (self.index / "files.tsv", self.index / "hashes.tsv"):
            lines = path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), len(names))
            self.assertTrue(all(len(line.split("\t")) == 4 for line in lines))
        files, hashes = count.load(self.index)
        self.assertEqual(files, records)
        self.assertEqual(set(hashes), set(names))
        run("report", str(self.index))
        self.assertEqual(set(json.loads((self.index / "report.json").read_bytes())), set(folders))

    def test_walk_omits_line_breaks_before_descending_or_opening(self):
        entries = [SimpleNamespace(name="bad" + sep + "name") for sep in ("\n", "\r", "\v", "\x85", "\u2028")]
        with patch.object(count.os, "scandir", return_value=entries):
            self.assertEqual(count.walk(self.root), [])

    @unittest.skipUnless(os.name == "posix", "requires POSIX file names")
    def test_real_posix_bytes_survive_and_newlines_are_excluded(self):
        for raw in (b"a-\xff", b"b-\xfe", b"bad\nrow"):
            try:
                (self.root / os.fsdecode(raw)).write_bytes(b"sample")
            except OSError as e:        # macOS (APFS) refuses a name that is not UTF-8: nothing to test on such a disk
                self.skipTest(f"this disk refuses the file name {raw!r}: {e}")
        self.assertIn("line breaks: 1", run("build", str(self.root), str(self.index)))
        files, hashes = count.load(self.index)
        self.assertTrue({b"a-\xff", b"b-\xfe"}.issubset({os.fsencode(name) for name in hashes}))
        self.assertFalse(any("\n" in f[0] for f in files))

    def test_cli_outputs_utf8_even_with_a_legacy_console_encoding(self):
        (self.root / "日本語").mkdir()
        (self.root / "日本語" / "a.txt").write_text("hello", encoding="utf-8")
        run("build", str(self.root), str(self.index))
        setup = ("import sys, runpy; sys.stdout.reconfigure(encoding='ascii'); sys.argv = sys.argv[1:]; "
                 "runpy.run_path(sys.argv[0], run_name='__main__')")
        result = subprocess.run([sys.executable, "-I", "-B", "-c", setup, str(scripts / "count.py"), "report",
                                 str(self.index)], capture_output=True, timeout=15, check=True)
        self.assertIn("日本語", result.stdout.decode("utf-8"))

    def test_walk_opens_nothing(self):
        # Apart from the link test: an account that cannot create links still checks this.
        opened = AssertionError("walk opened a file")
        with patch("builtins.open", side_effect=opened), patch("io.open", side_effect=opened), \
                patch.object(count.os, "open", side_effect=opened), patch.object(count, "file_hash", side_effect=opened):
            names = [f[0] for f in count.walk(str(self.root))]
        self.assertIn("a/one.txt", names)
        self.assertIn("a/.env", names)

    def test_walk_follows_no_link(self):
        try:
            os.symlink(self.tmp.name, self.root / "loop", target_is_directory=True)
        except OSError:
            self.skipTest("this account cannot create links")
        names = [f[0] for f in count.walk(str(self.root))]
        self.assertFalse(any(n.startswith("loop/") for n in names))


if __name__ == "__main__":
    unittest.main()
