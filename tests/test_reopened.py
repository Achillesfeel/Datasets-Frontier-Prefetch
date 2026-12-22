"""Findings first closed as not shown, then re-opened by reading the code on both sides."""
import argparse
import contextlib
import io
import json
import os
import socket
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import count  # noqa: E402
import holder  # noqa: E402
import meaning_packet as mp  # noqa: E402


class SelfConnected:
    def __init__(self, port):
        self.name = ("127.0.0.1", port)

    def getsockname(self):
        return self.name

    getpeername = getsockname

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass


class Reopened(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()

    def test_x115_a_probe_that_reached_itself_is_not_a_listener(self):
        with socket.socket() as taken:
            taken.bind(("127.0.0.1", 0))
            taken.listen(1)
            with self.assertRaises(OSError):
                holder.listen(taken.getsockname()[1])
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        with mock.patch.object(holder.socket, "create_connection", lambda addr, timeout=None: SelfConnected(addr[1])):
            server = holder.listen(port)
        self.addCleanup(server.server_close)
        self.assertEqual(server.server_address[1], port)

    def test_x120_one_folder_typed_in_two_cases_is_one_root(self):
        """macOS: resolve() keeps the case that was typed. Simulated by a resolve() that does nothing."""
        (self.base / "Proj").mkdir()
        if not (self.base / "proj").is_dir():
            self.skipTest("this volume tells the two names apart")
        with mock.patch.object(Path, "resolve", lambda self, strict=False: self):
            count.bind_root(self.base / "Proj", self.base / "index")
            count.bind_root(self.base / "proj", self.base / "index")        # raised "belongs to another root"
            (self.base / "Other").mkdir()
            with self.assertRaises(ValueError):
                count.bind_root(self.base / "Other", self.base / "index")

    def test_h141_a_runtime_that_is_found_but_broken_falls_back_to_keywords(self):
        root, out = self.base / "proj", self.base / "out"
        root.mkdir()
        (root / "a.py").write_text("def limit():\n    return 3\n", encoding="utf-8")
        report = self.base / "q.md"
        report.write_text("where is the limit", encoding="utf-8")
        said = io.StringIO()
        with mock.patch.object(mp, "missing_parts", return_value=[]), \
                mock.patch.object(mp, "fastest", side_effect=ImportError("DLL load failed")), contextlib.redirect_stdout(said):
            code = mp.main(["--root", str(root), "--report", str(report), "--out-dir", str(out), "--model-dir", "m", "--jsonl"])
        row = json.loads(said.getvalue().splitlines()[0])
        self.assertEqual((code, row["ok"], row["method"]), (0, True, "keywords"))
        self.assertIn("ImportError", json.dumps(row))

    def test_g199_a_stop_file_left_from_the_last_count_does_not_stop_the_next(self):
        root, index = self.base / "proj", self.base / "index"
        root.mkdir()
        for name in ("a.txt", "b.txt"):
            (root / name).write_text("same", encoding="utf-8")
        index.mkdir()
        (index / "STOP").touch()
        with mock.patch.object(sys, "argv", ["count.py", "build", str(root), str(index)]), contextlib.redirect_stdout(io.StringIO()) as said:
            count.main()
        self.assertNotIn("stopped by the STOP file", said.getvalue())
        self.assertEqual(len(count.read_hashes(index / "hashes.tsv")), 2)

    def test_a_refused_build_leaves_the_stop_for_the_running_one(self):
        root, index = self.base / "proj", self.base / "index"
        root.mkdir()
        index.mkdir()
        (index / "STOP").touch()
        with mock.patch.object(count, "only_build", side_effect=ValueError("another build is using this index")), self.assertRaises(ValueError):
            count.build(argparse.Namespace(root=str(root), index=str(index)))
        self.assertTrue((index / "STOP").exists())

    def test_a_killed_cache_write_is_cleared_under_either_name(self):
        import numpy as np
        old = time.time() - 10 * mp.VectorCache.STALE
        for name in ("a" * 32 + ".12.tmp", "b" * 32 + ".12." + "c" * 16 + ".tmp", "notes.tmp"):
            (self.base / name).write_bytes(b"half")
            os.utime(self.base / name, (old, old))
        mp.VectorCache(self.base).save(self.base / ("d" * 32 + ".npz"), {b"k" * 16: np.zeros(3, np.float32)}, [b"k" * 16])
        self.assertEqual([p.name for p in self.base.glob("*.tmp")], ["notes.tmp"])

    def test_a_folder_that_cannot_be_listed_keeps_its_hashes(self):
        root, index = self.base / "proj", self.base / "index"
        for name in ("a/one.txt", "b/two.txt", "b/three.txt"):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text("same", encoding="utf-8")

        def build():
            with mock.patch.object(sys, "argv", ["count.py", "build", str(root), str(index)]), contextlib.redirect_stdout(io.StringIO()):
                count.main()
            return set(count.read_hashes(index / "hashes.tsv"))
        everything = build()
        self.assertEqual(len(everything), 3)
        real = os.scandir

        def away(path):
            if str(path).replace("\\", "/").rstrip("/").endswith("/b"):
                raise PermissionError("the drive is not there")
            return real(path)
        with mock.patch.object(count.os, "scandir", away):
            self.assertEqual(build(), everything)
        (root / "b" / "two.txt").unlink()
        self.assertEqual(build(), {"a/one.txt", "b/three.txt"})       # really gone: dropped

    def test_a_failed_close_never_puts_its_older_list_back(self):
        import numpy as np
        import save
        with mock.patch.object(save.atexit, "register", lambda f: f):
            first = save.Saver(self.base / "i", "m", 8)
            first.add(["h1"], [np.zeros(2, np.float32)], ["one"])
            with mock.patch.object(save.Saver, "_manifest", side_effect=OSError("disk full")), self.assertRaises(OSError):
                first.close()
            second = save.Saver(self.base / "i", "m", 8)
            second.add(["h2"], [np.zeros(2, np.float32)], ["two"])
            second.close()
            before = (self.base / "i" / "manifest.json").read_bytes()
            first.close()                                             # what atexit does at the end
        self.assertEqual((self.base / "i" / "manifest.json").read_bytes(), before)

    def test_markup_after_a_closed_comment_is_code(self):
        import questions
        page = ["<!-- save --> <button>Save</button>", "<!-- old", "save handler", "end --> <b>x</b>", "<!-- whole -->", "<p>y</p>"]
        self.assertEqual([questions.comment("a.vue", l, page, n) for n, l in enumerate(page, 1)], [False, True, True, False, True, False])


if __name__ == "__main__":
    unittest.main()
