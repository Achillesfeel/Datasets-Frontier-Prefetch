"""Tests for count.py. Offline."""
import builtins
import contextlib
import errno
import hashlib
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import types
import unicodedata
import unittest
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import count
import folder_packet as fp

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts"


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
        result = subprocess.run([sys.executable, "-I", "-B", "-c", setup, str(SCRIPTS / "count.py"), "report",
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


class Full:
    """A file that was created but cannot be written: the disk filled or the build was killed."""
    def __init__(self, fh):
        self.fh = fh

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.fh.close()
        return False

    def write(self, data):
        raise OSError(28, "No space left on device")


def test_marker_appears_complete_or_not_at_all(tmp_path, monkeypatch):
    root, index = tmp_path / "tree", tmp_path / "index"
    root.mkdir()
    marker = index / "ROOT.sha256"
    digest = hashlib.sha256(os.fsencode(root.resolve())).hexdigest().encode("ascii") + b"\n"
    real_open = Path.open

    def full_disk(self, mode="r", *args, **kwargs):
        fh = real_open(self, mode, *args, **kwargs)
        return Full(fh) if mode == "xb" else fh

    with monkeypatch.context() as m:
        m.setattr(Path, "open", full_disk)
        with pytest.raises(OSError):
            count.bind_root(root, index)
    assert not marker.exists(), "an empty marker was left behind by the failed first build"
    assert count.bind_root(root, index) == root.resolve()
    assert marker.read_bytes() == digest

    marker.unlink()

    def rival_first(self, mode="r", *args, **kwargs):
        if mode == "xb" and not marker.exists():
            marker.write_bytes(digest)             # a concurrent first build on the same root gets there first
        return real_open(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", rival_first)
    assert count.bind_root(root, index) == root.resolve()
    assert marker.read_bytes() == digest
    assert os.listdir(index) == ["ROOT.sha256"]


def test_root_inside_secret_folder_is_not_opened(tmp_path, monkeypatch):
    monkeypatch.setattr(count.code_packet, "SECRET_FOLDERS", frozenset({"vaultdir"}))
    plain = tmp_path / "plain"
    secret_root = tmp_path / "VaultDir"
    below = secret_root / "sub"
    for folder in (plain, secret_root, below):
        folder.mkdir(parents=True)
        (folder / "one.txt").write_text("same words here", encoding="utf-8")
        (folder / "copy.txt").write_text("same words here", encoding="utf-8")

    # control: an ordinary root is still walked as non-secret
    assert [f[3] for f in count.walk(str(plain))] == [False, False]
    # ROOT is itself a secret folder, or lies below one
    assert all(f[3] for f in count.walk(str(secret_root)))
    assert all(f[3] for f in count.walk(str(below)))

    opened = []
    real_hash = count.file_hash

    def spy(path):
        opened.append(path)
        return real_hash(path)

    monkeypatch.setattr(count, "file_hash", spy)
    index = tmp_path / "index"
    count.build(SimpleNamespace(root=str(below), index=str(index), threads="1", seconds=0, meter=15))
    assert opened == []
    assert (index / "hashes.tsv").read_text(encoding="utf-8") == ""
    flags = [line.split("\t")[2] for line in (index / "files.tsv").read_text(encoding="utf-8").splitlines()]
    assert flags == ["1", "1"]


def test_tuning_ranks_unrounded_rate(tmp_path, monkeypatch, capsys):
    root, index = tmp_path / "tree", tmp_path / "index"
    root.mkdir()
    for i in range(2000):                      # same size, different content: all need a hash
        (root / f"f{i:04d}.txt").write_text(f"{i:08d}", encoding="utf-8")
    now = [0.0]
    # seconds each tuning run of 500 files appears to take: 2.0, 2.4, 2.3 and 1.6 files/s
    cost = {1: 250.0, 4: 500 / 2.4, 8: 500 / 2.3, 16: 312.5}
    used = []

    class Pool(ThreadPoolExecutor):
        def __init__(self, threads):
            super().__init__(threads)
            self.threads = threads
            used.append(threads)

        def __exit__(self, *exc):
            result = super().__exit__(*exc)
            now[0] += cost[self.threads]
            return result

    monkeypatch.setattr(count, "ThreadPoolExecutor", Pool)
    monkeypatch.setattr(count, "time", SimpleNamespace(perf_counter=lambda: now[0]))
    monkeypatch.setattr(sys, "argv", ["count.py", "build", str(root), str(index), "--meter", "0"])
    count.main()
    out = capsys.readouterr().out
    assert "tuning (files/s, MB/s) by readers:" in out
    assert used[:4] == [1, 4, 8, 16]
    # every rate rounds to 2 files/s; the fastest measured setting (4 readers) must still win
    assert "-> 4 readers" in out, out
    assert used[-1] == 4


def test_torn_hash_line_is_ignored(tmp_path, monkeypatch, capsys):
    def run(*argv):
        monkeypatch.setattr(sys, "argv", ["count.py", *argv])
        count.main()
        return capsys.readouterr().out

    root, index = tmp_path / "tree", tmp_path / "index"
    for rel in ("a/one.txt", "b/copy.txt"):
        (root / rel).parent.mkdir(parents=True)
        (root / rel).write_text("same words here", encoding="utf-8")
    run("build", str(root), str(index), "--threads", "1")
    hp = index / "hashes.tsv"
    lines = hp.read_bytes().splitlines(keepends=True)
    assert len(lines) == 2
    # A killed build: the second record is lost and the file ends inside an escaped path, mid UTF-8 character.
    hp.write_bytes(lines[0] + b'7\t1\tabc\t./"dir/na\xc3')

    # Before the fix this report exits 2 on the torn tail.
    assert "still to hash: 1" in run("report", str(index))
    # The next build must not join its first record to the torn tail.
    assert "pending hashes: 0" in run("build", str(root), str(index), "--threads", "1")
    out = run("report", str(index))
    assert "still to hash: 0" in out
    assert "extra copies: 1 files" in out
    assert sorted(count.read_hashes(hp)) == ["a/one.txt", "b/copy.txt"]


def test_hashes_table_is_compacted(tmp_path, monkeypatch):
    root, index = tmp_path / "tree", tmp_path / "index"
    root.mkdir()
    for name in ("a.txt", "b.txt"):
        (root / name).write_text("same words here", encoding="utf-8")
    a = SimpleNamespace(root=str(root), index=str(index), threads="1", seconds=0, meter=15)

    def lines():
        return (index / "hashes.tsv").read_text(encoding="utf-8").splitlines()

    count.build(a)
    assert len(lines()) == 2
    for round_no in (1, 2, 3):
        stamp = (1_600_000_000 + round_no * 1000) * 10**9
        for name in ("a.txt", "b.txt"):
            os.utime(root / name, ns=(stamp, stamp))
        count.build(a)
    # one current line per path, not one per re-hash
    assert len(lines()) == 2
    assert sorted(line.split("\t", 3)[3] for line in lines()) == ["a.txt", "b.txt"]
    # the kept hashes are still reused: a build with no file touched reads none again
    hashed = []
    monkeypatch.setattr(count, "file_hash", lambda path: hashed.append(path))
    count.build(a)
    monkeypatch.undo()
    assert hashed == []
    assert len(lines()) == 2
    (root / "b.txt").unlink()
    count.build(a)
    assert [line.split("\t", 3)[3] for line in lines()] == ["a.txt"]


def test_meter_zero_prints_no_progress(tmp_path, monkeypatch, capsys):
    root, index = tmp_path / "tree", tmp_path / "index"
    root.mkdir()
    for name in ("one.txt", "two.txt", "three.txt"):
        (root / name).write_text("same words here", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["count.py", "build", str(root), str(index), "--threads", "1", "--meter", "0"])
    count.main()
    out = capsys.readouterr().out
    assert "finished | hashed 3 files" in out
    progress = [line for line in out.splitlines() if line.rstrip().endswith("readers")]
    assert progress == [], f"--meter 0 still printed progress lines: {progress}"


def run_count(*argv):
    out = io.StringIO()
    with patch.object(sys, "argv", ["count.py", *map(str, argv)]), contextlib.redirect_stdout(out):
        count.main()
    return out.getvalue()


def run_packets(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = fp.main([str(a) for a in argv])
    return code, json.loads(out.getvalue())


class Temp(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root, self.index = self.base / "tree", self.base / "index"
        self.root.mkdir()

    def make(self, files, root=None):
        for rel, body in files.items():
            p = (root or self.root) / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body, encoding="utf-8", newline="\n")


class OldEntry:
    """A DirEntry as Python 3.10 and 3.11 give it: no is_junction."""
    def __init__(self, entry):
        self.entry = entry

    def __getattr__(self, name):
        if name == "is_junction":
            raise AttributeError(name)
        return getattr(self.entry, name)


class LinksCount(Temp):
    @unittest.skipUnless(os.name == "nt", "junctions are a Windows feature")
    def test_a_junction_is_skipped_without_is_junction(self):
        import _winapi
        self.make({"real/a.txt": "same words"})
        _winapi.CreateJunction(str(self.root / "real"), str(self.root / "again"))
        scandir = os.scandir
        skipped = Counter()
        with patch.object(count.os, "scandir", lambda p: [OldEntry(e) for e in scandir(p)]):
            names = [f[0] for f in count.walk(self.root, skipped=skipped)]
        self.assertEqual(names, ["real/a.txt"])
        self.assertEqual(skipped["links"], 1)

    def records(self, n):
        return [(f"d/{i:05}", 9, 1, False) for i in range(n)]

    def test_every_reader_count_is_timed_on_the_same_mix(self):
        small, big = self.records(500), [(f"e/{i:05}", 900, 1, False) for i in range(1500)]
        rates = []
        real = count.ThreadPoolExecutor

        class Pool(real):
            def map(self, fn, part):
                rates.append(sum(f[1] for f in part) / len(part))
                return super().map(fn, part)
        with patch.object(count, "walk", return_value=small + big), patch.object(count, "file_hash", return_value="x"), \
                patch.object(count, "ThreadPoolExecutor", Pool):
            run_count("build", self.root, self.index)
        self.assertEqual(len(set(rates[:4])), 1, rates[:4])

    def test_a_second_build_on_one_index_is_refused_then_allowed(self):
        self.make({"a.txt": "one", "b.txt": "two"})
        seen = []

        def second(path):
            if not seen:
                seen.append("")
                with contextlib.redirect_stderr(io.StringIO()) as err:
                    try:
                        run_count("build", self.root, self.index)
                    except SystemExit as exc:
                        seen[:] = [exc.code, err.getvalue()]
            return "abc"
        with patch.object(count, "file_hash", second):
            run_count("build", self.root, self.index, "--threads", "1")
        self.assertEqual(seen[0], 2)
        self.assertIn("another build is using this index", seen[1])
        self.assertIn("already hashed", run_count("build", self.root, self.index))

    def test_tuning_hashes_are_kept_and_no_file_is_read_twice(self):
        reads = []
        with patch.object(count, "walk", return_value=self.records(2100)), \
                patch.object(count, "file_hash", side_effect=lambda p: reads.append(p) or "abc"):
            out = run_count("build", self.root, self.index)
            self.assertEqual((len(reads), len(set(reads))), (2100, 2100))
            self.assertIn("tuning (files/s", out)
            self.assertIn("finished | hashed 2,100 files", out)
            self.assertIn("pending hashes: 0", out)
            self.assertIn("to do 0", run_count("build", self.root, self.index))

    def test_seconds_covers_the_tuning(self):
        reads = []                                 # a list: several readers can lose a step of a mock's call_count

        def slow(path):
            time.sleep(0.01)                       # 2,000 files here take over 7 seconds to tune
            reads.append(path)
            return "abc"
        with patch.object(count, "walk", return_value=self.records(2100)), patch.object(count, "file_hash", side_effect=slow):
            out = run_count("build", self.root, self.index, "--seconds", "1")
        self.assertIn("stopped at 1s", out)
        self.assertLess(len(reads), 500)
        self.assertEqual(len(count.read_hashes(self.index / "hashes.tsv")), len(reads))     # what was read is kept

    def test_stop_and_meter_work_inside_a_batch(self):
        reads = []                                 # a list: two readers can lose a step of a mock's call_count

        def slow(path):
            time.sleep(0.02)
            if path.endswith("00040"):
                (self.index / "STOP").touch()
            reads.append(path)
            return "abc"
        with patch.object(count, "walk", return_value=self.records(500)), patch.object(count, "file_hash", side_effect=slow):
            out = run_count("build", self.root, self.index, "--threads", "2", "--meter", "0.1")
        self.assertIn("stopped by the STOP file", out)
        self.assertLess(len(reads), 400)
        self.assertGreaterEqual(out.count("2 readers"), 2)
        self.assertIn(f"pending hashes: {500 - len(reads)}", out)

    def test_the_report_does_not_rescan_a_copy_group_for_every_member(self):
        records = [(f"a/b/{i:04}", 9, 1, False) for i in range(300)] + [("a/c/x", 9, 1, False)]
        with patch.object(count, "walk", return_value=records), \
                patch.object(count, "file_hash", side_effect=lambda p: "other" if p.endswith("x") else "same"):
            run_count("build", self.root, self.index)
        calls = Counter()

        def probe(frame, event, arg):
            if event == "call":
                calls.update([frame.f_code.co_name, "every call"])
            elif event == "c_call":
                calls.update(["every call"])
        sys.setprofile(probe)
        try:
            run_count("report", self.index)
        finally:
            sys.setprofile(None)
        self.assertLessEqual(calls["top"], 2 * len(records))
        # A rescan under any other name: about 30 calls a file are made now, and one per pair of copies would be 300 more.
        self.assertGreater(calls["every call"], len(records))
        self.assertLess(calls["every call"], 100 * len(records))
        self.assertEqual(json.loads((self.index / "report.json").read_bytes()),
                         {"a/b": [300, 2700, 0, 0, 300, 2700], "a/c": [1, 9, 0, 0, 0, 0]})

    def test_copies_in_two_folders_still_count_as_outside(self):
        self.make({"a/1": "same", "a/2": "same", "b/3": "same"})
        run_count("build", self.root, self.index)
        run_count("report", self.index, "--depth", "1")
        self.assertEqual(json.loads((self.index / "report.json").read_bytes()), {"a": [2, 8, 2, 8, 0, 0], "b": [1, 4, 1, 4, 0, 0]})


class Packets(Temp):
    def test_what_cannot_be_listed_or_measured_is_reported(self):
        self.make({"a.md": "kept\n", "results/r.md": "never seen\n", "gone.md": "x\n"})
        scandir, lstat = os.scandir, os.lstat

        def no_list(path):
            if Path(path).name == "results":
                raise PermissionError(13, "denied", str(path))
            return scandir(path)

        def no_size(path, **kw):
            if Path(path).name == "gone.md":
                raise PermissionError(13, "denied", str(path))
            return lstat(path, **kw)
        with patch.object(os, "scandir", no_list), patch.object(os, "lstat", no_size):
            text, facts = fp.build(self.root, 2000, 100)
        self.assertEqual((facts["unreadable_skipped"], facts["size_skipped"], facts["shown"]), (2, 0, 1))
        self.assertIn("counted as unreadable in the last line: 2 (gone.md, results)", text)
        self.assertNotIn("all 1 text files", text)
        self.assertIn("2 unreadable", text)

    def test_one_system_call_per_file(self):
        self.make({f"d/{i:02}.py": "x" for i in range(50)})
        calls = Counter()

        def counted(name, real):
            return lambda *a, **kw: calls.update([name]) or real(*a, **kw)
        # Every way to ask about a file a second time, not only the three the old code used. Path.stat and Path.open
        # are named too: Python 3.10's pathlib keeps its own reference to os.stat.
        asks = [(os, n) for n in ("lstat", "stat", "open")] + [(os.path, n) for n in ("islink", "getsize", "isfile", "exists", "isdir")] \
            + [(Path, "stat"), (Path, "open"), (io, "open"), (builtins, "open")]
        with contextlib.ExitStack() as stack:
            for where, name in asks:
                stack.enter_context(patch.object(where, name, counted(name, getattr(where, name))))
            texts = fp.scan(self.root)[0]
        self.assertEqual(texts, [(f"d/{i:02}.py", 1) for i in range(50)])
        self.assertLess(sum(calls.values()), 60, calls)

    def test_an_odd_name_does_not_lose_the_folder(self):
        self.make({"ok.md": "fine\n"})
        bad = "caf\udce9"
        try:
            (self.root / bad).mkdir()
            (self.root / bad / f"{bad}.md").write_bytes(b"odd\n")
            (self.root / f"x.{bad}").write_text("odd\n", encoding="utf-8")
        except OSError:
            self.skipTest("this file system refuses such names")
        code, rows = run_packets("--out-dir", self.base / "out", self.root)
        self.assertEqual((code, rows[0]["ok"]), (0, True), rows)
        text = Path(rows[0]["out"]).read_text(encoding="utf-8")
        self.assertIn("fine", text)
        self.assertIn(r"### caf\udce9/caf\udce9.md (4 bytes, whole)", text)

    def test_a_rerun_with_out_dir_inside_gives_the_same_packet(self):
        self.make({"a.md": "one\n", "packets/mine.md": "my note\n", "sub/b.md": "two\n"})
        for out_dir in (self.root / "packets", self.root):
            with self.subTest(out_dir=out_dir.name):
                args = ("--out-dir", out_dir, self.root, self.root / "sub")
                first = run_packets(*args)
                texts = [Path(r["out"]).read_bytes() for r in first[1]]
                self.assertEqual(run_packets(*args), first)
                self.assertEqual([Path(r["out"]).read_bytes() for r in first[1]], texts)
                self.assertIn(b"my note", texts[0])         # only this script's packets are left out
                for r in first[1]:
                    Path(r["out"]).unlink()

    def test_every_folder_gets_its_own_file(self):
        cases = (["a/x/data", "b/x/data"], ["x/a", "y/a", "z/x-a"], ["z/x-a", "x/a", "y/a"], ["p/Data", "q/data"],
                 ["a/x/d", "b/x/d", "c/x-d-2"])
        for i, folders in enumerate(cases):
            with self.subTest(folders=folders):
                base = self.base / str(i)
                for f in folders:
                    self.make({f"{f}/n.md": f"from {f}\n"}, base)
                code, rows = run_packets("--out-dir", base / "out", *(base / f for f in folders))
                self.assertEqual(code, 0)
                for f, r in zip(folders, rows):
                    self.assertIn(f"from {f}\n", Path(r["out"]).read_text(encoding="utf-8"))

    def test_names_that_worked_before_do_not_change(self):
        self.assertEqual(fp.out_names(["x/run", "y/run", "z/other"]), ["x-run.md", "y-run.md", "other.md"])
        self.assertEqual(len(set(fp.out_names(["x/run", "x/run"]))), 1)       # one folder given twice: one packet


def test_nfs_exclusive_lock_needs_writable_marker(tmp_path, monkeypatch):
    out = tmp_path / "index"
    out.mkdir()
    marker = out / "ROOT.sha256"
    text = b"0" * 64 + b"\n"
    marker.write_bytes(text)
    held = []

    def flock(fh, flags):
        # Linux NFS: flock is emulated with fcntl locks, so LOCK_EX needs a descriptor open for writing.
        if not fh.writable():
            raise OSError(errno.EBADF, "Bad file descriptor")
        if held:
            raise BlockingIOError(errno.EAGAIN, "Resource temporarily unavailable")
        held.append(fh)

    fake = types.SimpleNamespace(flock=flock, LOCK_EX=2, LOCK_NB=4)
    monkeypatch.setitem(sys.modules, "fcntl", fake)
    monkeypatch.setattr(os, "name", "posix")
    try:
        with count.only_build(out):
            with pytest.raises(ValueError, match="another build"):
                with count.only_build(out):
                    pass
    finally:
        monkeypatch.undo()
    assert len(held) == 1
    assert marker.read_bytes() == text


def test_dataless_file_is_not_opened(tmp_path, monkeypatch):
    evicted = tmp_path / "evicted.mov"
    local = tmp_path / "local.mov"
    evicted.write_bytes(b"same size body")
    local.write_bytes(b"same size body")

    real_lstat = os.lstat

    def fake_lstat(path, *args, **kwargs):
        st = real_lstat(path, *args, **kwargs)
        if os.path.basename(os.fspath(path)) == "evicted.mov":
            # What macOS reports for a file evicted by Optimize Mac Storage (SF_DATALESS).
            return SimpleNamespace(st_flags=0x40000000, st_mode=st.st_mode, st_size=st.st_size, st_mtime_ns=st.st_mtime_ns)
        return st

    opened = []

    def spy_open(path, *args, **kwargs):
        opened.append(os.path.basename(os.fspath(path)))
        return builtins.open(path, *args, **kwargs)

    monkeypatch.setattr(count.os, "lstat", fake_lstat)
    monkeypatch.setattr(count, "open", spy_open, raising=False)

    assert count.file_hash(str(evicted)) is None, "a dataless file must not be hashed"
    assert "evicted.mov" not in opened, "a dataless file must not be opened (opening downloads it)"

    digest = count.file_hash(str(local))
    assert digest and len(digest) == 32, "a downloaded file is still hashed"
    assert opened == ["local.mov"]


def test_unreadable_files_are_reported(tmp_path, monkeypatch, capsys):
    root, index = tmp_path / "tree", tmp_path / "index"
    for rel, body in {"a/one.txt": "same words here", "b/copy.txt": "same words here", "b/locked.txt": "other words 123"}.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")

    real_open = builtins.open

    def fake_open(path, *args, **kwargs):
        # Simulate a POSIX mode-000 / root-owned file: lstat works, open fails with EACCES.
        if str(path).endswith("locked.txt"):
            raise PermissionError(13, "Permission denied", str(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(count, "open", fake_open, raising=False)
    monkeypatch.setattr(sys, "argv", ["count.py", "build", str(root), str(index), "--threads", "1"])
    count.main()
    last = capsys.readouterr().out.strip().splitlines()[-1]

    assert last.startswith("finished | hashed 2 files")
    assert "pending hashes: 1" in last
    assert "unreadable: 1" in last
    hashed = (index / "hashes.tsv").read_text(encoding="utf-8")
    assert "locked.txt" not in hashed


def test_folder_column_uses_display_width(tmp_path, capsys):
    # The index holds names as macOS or Linux lists them, so no such file system is needed.
    def nfd(text):
        return unicodedata.normalize("NFD", text)

    accented = nfd("Donn\u00e9es/\u00c9t\u00e9")
    # folder -> (the part that is shown, the spaces that fill it to 46 columns)
    cases = {
        accented: (accented, 35),
        "x\u0303": ("x\u0303", 45),                              # no composed form exists
        "\u0430\u0301": ("\u0430\u0301", 45),                    # Cyrillic, no composed form
        "\u2126": ("\u2126", 45),                                # NFC would change this character
        "\u65e5\u672c\u8a9e": ("\u65e5\u672c\u8a9e", 40),        # three wide characters
        nfd("\ud55c\uae00"): (nfd("\ud55c\uae00"), 42),          # Hangul split into letters
        nfd("\u304c"): (nfd("\u304c"), 44),                      # kana with a split voicing mark
        "a" * 45 + "x\u0303": ("a" * 45 + "x\u0303", 0),         # 47 code points, 46 columns
        "b" * 45 + "x\u0303tail": ("b" * 45 + "x\u0303", 0),     # the cut keeps the accent
        "c" * 45 + "\u65e5": ("c" * 45, 1),                      # a wide character does not fit in one column
        "d" * 50: ("d" * 46, 0),
    }
    table = "".join(f"5\t1\t0\t{folder}/a.txt\n" for folder in ["plain", *cases])
    (tmp_path / "files.tsv").write_text(table, encoding="utf-8", newline="\n")
    count.report(SimpleNamespace(index=str(tmp_path), depth=2, top=40))
    lines = capsys.readouterr().out.split("\n")
    plain = next(line for line in lines if line.startswith("plain"))
    assert plain[:46] == "plain" + " " * 41
    numbers = plain[46:]                                         # every folder has one file of the same size
    wrong = [ascii(folder) for folder, (shown, pad) in cases.items() if shown + " " * pad + numbers not in lines]
    assert wrong == []
    saved = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert set(saved) == {"plain", *cases}


class PosixPipe(io.FileIO):
    """A real pipe that reports a missing reader as POSIX does (EPIPE), on Windows too."""

    def write(self, data):
        try:
            return super().write(data)
        except OSError:
            raise BrokenPipeError(errno.EPIPE, "Broken pipe") from None


def run_without_reader(monkeypatch, raw, line_buffering, *argv):
    reader, writer = os.pipe()
    os.close(reader)
    out = io.TextIOWrapper(io.BufferedWriter(raw(writer, "w")), encoding="utf-8", line_buffering=line_buffering)
    code = 0
    with monkeypatch.context() as m:
        m.setattr(sys, "argv", ["count.py", *argv])
        m.setattr(sys, "stdout", out)
        try:
            count.main()
        except SystemExit as stop:
            code = stop.code
    return code, out


def test_closed_pipe_does_not_stop_the_work(tmp_path, monkeypatch, capsys):
    root = tmp_path / "tree"
    for rel in ("a/one.txt", "b/copy.txt"):
        (root / rel).parent.mkdir(parents=True)
        (root / rel).write_text("same words here", encoding="utf-8")
    cases = [(raw, lines) for raw in (PosixPipe, io.FileIO) for lines in (True, False)]
    for i, (raw, lines) in enumerate(cases):
        index = tmp_path / f"index{i}"
        code, out = run_without_reader(monkeypatch, raw, lines, "build", str(root), str(index), "--threads", "1")
        err = capsys.readouterr().err
        assert code == 0 and err == "", (code, err)
        out.close()  # the flush at exit must not fail either
        assert set(count.read_hashes(index / "hashes.tsv")) == {"a/one.txt", "b/copy.txt"}

        code, out = run_without_reader(monkeypatch, raw, lines, "report", str(index))
        err = capsys.readouterr().err
        assert code == 0 and err == "", (code, err)
        out.close()
        assert set(json.loads((index / "report.json").read_text(encoding="utf-8"))) == {"a", "b"}


def test_help_separates_exact_seconds_from_delayed_stop():
    text = " ".join(count.__doc__.split())
    assert "--seconds stops the hashing, tuning included, before the next file is opened." in text
    assert "A file named STOP in INDEX does the same within about half a second" in text
    assert "--seconds and a file named STOP" not in text


def run_marker(*argv):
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


    def test_without_hard_links_a_lost_race_accepts_its_own_marker(self):
        def link(src, dst):
            Path(dst).write_bytes(Path(src).read_bytes())      # the other first build of the same root wins here
            no_hard_links(src, dst)
        with patch.object(count.os, "link", link):
            try:
                count.bind_root(self.root, self.index)
            except FileExistsError as exc:
                self.fail(f"the marker is this root's own, yet the build got a raw FileExistsError: {exc}")
        self.assertEqual(len((self.index / "ROOT.sha256").read_bytes()), 65)

    def test_without_hard_links_a_lost_race_to_another_root_is_refused(self):
        def link(src, dst):
            Path(dst).write_bytes(b"0" * 64 + b"\n")
            no_hard_links(src, dst)
        with patch.object(count.os, "link", link), self.assertRaisesRegex(ValueError, "another root"):
            count.bind_root(self.root, self.index)

    def test_without_hard_links_a_failed_write_leaves_no_marker(self):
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


    @unittest.skipUnless(os.name == "nt", "the stale folder listing is NTFS behaviour")
    def test_the_other_name_of_a_rewritten_hard_link_gets_its_new_size(self):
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


    def test_a_file_that_became_a_pipe_since_the_walk_is_not_opened(self):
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

    def test_a_file_that_became_a_link_since_the_walk_is_not_followed(self):
        outside = Path(self.tmp.name, "outside.txt")
        outside.write_text("not under ROOT", encoding="utf-8")
        path = self.root / "a" / "one.txt"
        path.unlink()
        try:
            os.symlink(outside, path)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"this user may not make links: {exc}")
        self.assertIsNone(count.file_hash(str(path)))


    @unittest.skipUnless(os.name == "nt", "only Windows refuses to replace an open file, and only there is it tried again")
    def test_a_table_held_open_for_a_moment_does_not_end_the_build(self):
        real, refused, naps = os.replace, [], []

        def replace(src, dst):
            if refused.count(Path(dst).name) < 2:              # a scanner has each table open for two tries
                refused.append(Path(dst).name)
                raise PermissionError(13, "The process cannot access the file because it is being used by another process")
            return real(src, dst)
        with patch.object(count.os, "replace", replace), patch.object(count.time, "sleep", naps.append):
            code, out, err = run_marker("build", str(self.root), str(self.index), "--threads", "1")
        self.assertEqual((code, err), (None, ""))
        self.assertEqual(sorted(refused), ["files.tsv"] * 2 + ["hashes.tsv"] * 2)
        self.assertEqual(len(count.read_hashes(self.index / "hashes.tsv")), 3)
        self.assertEqual(list(self.index.glob("*.tmp")), [])

    def test_a_lasting_refusal_is_still_an_error(self):
        def replace(src, dst):
            raise PermissionError(13, "Access is denied")
        with patch.object(count.os, "replace", replace), patch.object(count.time, "sleep", lambda s: None):
            code, out, err = run_marker("build", str(self.root), str(self.index), "--threads", "1")
        self.assertEqual(code, 2)
        self.assertIn("Access is denied", err)

    def test_a_bad_threads_value_is_refused_before_the_walk(self):
        for value in ("0", "-1", "fast", "1.5"):
            with self.subTest(value=value):
                code, out, err = run_marker("build", str(self.root), str(self.index), "--threads", value)
                self.assertEqual(code, 2)
                self.assertIn("--threads", err)
                self.assertNotIn("count:", out)
                self.assertFalse((self.index / "files.tsv").exists(), "the whole tree was counted first")

    def test_auto_and_whole_numbers_still_build(self):
        for value in ("auto", "1", "3"):
            with self.subTest(value=value):
                code, out, err = run_marker("build", str(self.root), str(self.index), "--threads", value)
                self.assertEqual((code, err), (None, ""))
        self.assertEqual(len(count.read_hashes(self.index / "hashes.tsv")), 3)

    def test_negative_seconds_is_refused_before_the_walk(self):
        code, out, err = run_marker("build", str(self.root), str(self.index), "--seconds", "-5")
        self.assertEqual(code, 2)
        self.assertIn("--seconds", err)
        self.assertNotIn("stopped at -5s", out)
        self.assertFalse((self.index / "files.tsv").exists())
        self.assertEqual(run_marker("build", str(self.root), str(self.index), "--seconds", "0", "--threads", "1")[0], None)


    def test_build_and_report_share_one_rule_for_what_is_hashed(self):
        with patch.object(count, "file_hash", return_value=None):          # nothing can be read: three hashes stay pending
            code, out, err = run_marker("build", str(self.root), str(self.index), "--threads", "1")
        self.assertIn("to do 3 ", out)
        self.assertIn("still to hash: 3", run_marker("report", str(self.index))[1])
        rule = lambda f: f[0].startswith("a/")                            # the next change to the rule, made in one place
        with patch.object(count, "eligible", rule, create=True), patch.object(count, "file_hash", return_value=None):
            built = run_marker("build", str(self.root), str(self.index), "--threads", "1")[1]
            told = run_marker("report", str(self.index))[1]
        self.assertIn("to do 0 ", built)                                   # a/one.txt now has no size match
        self.assertIn("still to hash: 0", told)
        self.assertNotIn("unverified", told)


    def test_a_failed_report_write_keeps_the_earlier_report(self):
        self.assertEqual(run_marker("build", str(self.root), str(self.index), "--threads", "1")[0], None)
        self.assertEqual(run_marker("report", str(self.index))[0], None)
        before = (self.index / "report.json").read_bytes()
        self.assertTrue(before.startswith(b"{") and before.endswith(b"}"))

        def full_disk(path, data, *args, **kwargs):
            path.write_bytes(data[:len(data) // 2].encode("utf-8"))
            raise OSError(errno.ENOSPC, "No space left on device")
        with patch.object(Path, "write_text", full_disk):
            code, out, err = run_marker("report", str(self.index))
        self.assertEqual(code, 2)
        self.assertIn("No space left", err)
        self.assertEqual((self.index / "report.json").read_bytes(), before)
        self.assertEqual(list(self.index.glob("*.tmp")), [])

    def test_a_report_still_writes_the_table(self):
        run_marker("build", str(self.root), str(self.index), "--threads", "1")
        self.assertEqual(run_marker("report", str(self.index), "--depth", "1")[0], None)
        import json
        self.assertEqual(set(json.loads((self.index / "report.json").read_bytes())), {"a", "b"})
        self.assertEqual(list(self.index.glob("*.tmp")), [])

    @unittest.skipUnless(os.name == "nt", "only Windows lists a file it does not open by name")
    def test_a_file_whose_name_windows_does_not_open_is_still_counted(self):
        names = [r for r, *_ in count.walk(str(self.root))]
        with patch.object(count.os, "stat", side_effect=FileNotFoundError(2, "The system cannot find the path")):
            self.assertEqual([r for r, *_ in count.walk(str(self.root))], names)
        self.assertTrue(names)
