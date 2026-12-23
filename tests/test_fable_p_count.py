"""Offline tests for review findings F109 to F125 in count.py and folder_packet.py. Standard library only."""
import builtins
from collections import Counter
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts"))
import count  # noqa: E402
import folder_packet as fp  # noqa: E402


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


class Count(Temp):
    @unittest.skipUnless(os.name == "nt", "junctions are a Windows feature")
    def test_f109_a_junction_is_skipped_without_is_junction(self):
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

    def test_f110_every_reader_count_is_timed_on_the_same_mix(self):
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

    def test_f111_a_second_build_on_one_index_is_refused_then_allowed(self):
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

    def test_f112_tuning_hashes_are_kept_and_no_file_is_read_twice(self):
        reads = []
        with patch.object(count, "walk", return_value=self.records(2100)), \
                patch.object(count, "file_hash", side_effect=lambda p: reads.append(p) or "abc"):
            out = run_count("build", self.root, self.index)
            self.assertEqual((len(reads), len(set(reads))), (2100, 2100))
            self.assertIn("tuning (files/s", out)
            self.assertIn("finished | hashed 2,100 files", out)
            self.assertIn("pending hashes: 0", out)
            self.assertIn("to do 0", run_count("build", self.root, self.index))

    def test_f112_seconds_covers_the_tuning(self):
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

    def test_f113_stop_and_meter_work_inside_a_batch(self):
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

    def test_f116_the_report_does_not_rescan_a_copy_group_for_every_member(self):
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

    def test_f116_copies_in_two_folders_still_count_as_outside(self):
        self.make({"a/1": "same", "a/2": "same", "b/3": "same"})
        run_count("build", self.root, self.index)
        run_count("report", self.index, "--depth", "1")
        self.assertEqual(json.loads((self.index / "report.json").read_bytes()), {"a": [2, 8, 2, 8, 0, 0], "b": [1, 4, 1, 4, 0, 0]})


class Packets(Temp):
    def test_f120_what_cannot_be_listed_or_measured_is_reported(self):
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

    def test_f121_one_system_call_per_file(self):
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

    def test_f122_an_odd_name_does_not_lose_the_folder(self):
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

    def test_f123_f125_a_rerun_with_out_dir_inside_gives_the_same_packet(self):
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

    def test_f124_every_folder_gets_its_own_file(self):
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

    def test_f124_names_that_worked_before_do_not_change(self):
        self.assertEqual(fp.out_names(["x/run", "y/run", "z/other"]), ["x-run.md", "y-run.md", "other.md"])
        self.assertEqual(len(set(fp.out_names(["x/run", "x/run"]))), 1)       # one folder given twice: one packet


if __name__ == "__main__":
    unittest.main()
