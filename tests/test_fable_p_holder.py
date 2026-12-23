"""Faults found by the review of holder.py: each test failed on the code before its fix. No model and no graphics card."""
import contextlib
import http.client
import io
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_holder_refresh import bare, holder, write  # noqa: E402

if holder is not None:
    import numpy as np


def fake_embed(texts):
    return np.ones((len(texts), 4), dtype=np.float32)


def put(h, *files):
    """Hold these files without a disk: (path, [(first line, last line, text), ...])."""
    for rel, chunks in files:
        for a, b, body in chunks:
            if body not in h.row:
                h.row[body] = len(h.hashes)
                h.hashes.append(body)
                h.texts.append(f"{rel}\n{body}")
        h._set_file({"p": rel, "s": 1, "m": 1, "c": [[a, b, body] for a, b, body in chunks]})
    h.vec = np.ones((len(h.hashes), 4), dtype=np.float32)


@unittest.skipIf(holder is None, "holder needs numpy")
class DiskTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        write(self.root / "src" / "main.py", "one = 1\ntwo = 2\n")
        self.h = bare(self.root)
        self.h.embed = fake_embed

    def test_a_folder_that_cannot_be_listed_is_not_a_deletion(self):
        """F130"""
        write(self.root / "top.py", "x = 1\n")
        write(self.root / "src" / "gone.py", "y = 1\n")
        self.h.refresh()
        (self.root / "src" / "gone.py").unlink()
        real = os.scandir

        def scandir(path):
            if str(path).replace("\\", "/").endswith("/src"):
                raise PermissionError("busy")
            return real(path)
        with mock.patch("os.scandir", scandir):
            out = self.h.refresh()
        self.assertEqual(set(self.h.files), {"top.py", "src/main.py"})      # a file known to be missing still goes
        self.assertEqual(out["deleted_files"], 1)

    def test_a_root_that_is_away_drops_nothing(self):
        """F130"""
        self.h.refresh()
        self.h.root = self.root / "away"
        with self.assertRaises(OSError):
            self.h.refresh()
        self.assertEqual(set(self.h.files), {"src/main.py"})
        self.assertFalse(self.h.refreshing)
        self.h.root = self.root
        self.assertEqual(self.h.refresh()["deleted_files"], 0)

    @unittest.skipUnless(os.name == "nt", "needs names that ignore case and a resolve() that gives the name on disk")
    def test_another_spelling_of_a_path_makes_no_second_record(self):
        """F131"""
        self.h.refresh()
        out = self.h.lines("SRC/Main.py", 1, 1)
        self.assertEqual((out["found"], out["path"], out["lines"]), (True, "src/main.py", [[1, "one = 1"]]))
        self.assertEqual(set(self.h.files), {"src/main.py"})
        self.assertEqual(self.h.find("one = 1")["places_in_all"], 1)
        self.assertEqual(self.h.confirm("SRC/Main.py", 1, "one = 1")["note"], "unchanged since it was indexed")

    def test_a_deleted_file_is_said_to_be_missing(self):
        """F132"""
        self.h.refresh()
        (self.root / "src" / "main.py").unlink()
        self.assertEqual(self.h.lines("src/main.py", 1, 1), {"found": False, "note": "the file is not on disk"})
        self.assertEqual(self.h.confirm("src/main.py", 1, "one")["note"], "the file is not on disk")
        self.assertIn("may read", self.h.lines("src/never.py", 1, 1)["note"])

    def test_a_changed_file_that_cannot_be_read_is_not_called_reread(self):
        """F133"""
        self.h.refresh()
        write(self.root / "src" / "main.py", "one = 100\ntwo = 2\n")
        write(self.root / "src" / "new.py", "three = 3\n")
        with mock.patch.object(Path, "read_bytes", side_effect=PermissionError("in use")):
            self.assertEqual(self.h.lines("src/main.py", 1, 1), {"found": False, "note": "the file changed but could not be read"})
            self.assertEqual(self.h.lines("src/new.py", 1, 1), {"found": False, "note": "the file could not be read"})
        self.assertEqual(self.h.lines("src/main.py", 1, 1)["lines"], [[1, "one = 100"]])

    def test_every_indexed_file_can_be_confirmed(self):
        """F129: only the exact names of skipped folders are skipped by the index, so their look-alikes are held."""
        write(self.root / "Venv" / "tool.py", "tool = 1\n")
        self.h.refresh()
        self.assertIn("Venv/tool.py", self.h.files)
        self.assertTrue(self.h.confirm("Venv/tool.py", 1, "tool = 1")["confirmed"])
        self.assertTrue(self.h.lines("Venv/tool.py", 1, 1)["found"])

    def test_new_chunks_are_not_compared_with_each_other(self):
        """F127"""
        compared = [0]

        class Hash(str):
            __hash__ = str.__hash__

            def __eq__(self, other):
                compared[0] += 1
                return str.__eq__(self, other)
        cut = [(i + 1, i + 1, f"v{i}", Hash(f"h{i}")) for i in range(1000)] + [(1001, 1001, "v0", Hash("h0"))]
        with mock.patch.object(holder.indexer, "file_chunks", lambda text: cut):
            self.assertEqual(self.h._reindex(["src/main.py"]), 1000)
        self.assertLess(compared[0], 10_000)                      # about 500,000 when each was looked for in a list


@unittest.skipIf(holder is None, "holder needs numpy")
class AnswerTests(unittest.TestCase):
    def setUp(self):
        self.h = bare(tempfile.gettempdir())
        self.h.device, self.h.terms, self.h.embed = "fake", holder.mp.TermCounts(holder.TERM_CHARS), fake_embed

    def test_find_reports_every_line_once(self):
        """F137"""
        first = "\n".join("TODO a TODO" if n in (5, 35) else f"x{n}" for n in range(1, 41))
        second = "\n".join("TODO a TODO" if n in (35, 60) else f"x{n}" for n in range(31, 71))
        put(self.h, ("a.py", [(1, 40, first), (31, 70, second)]), ("copy.py", [(1, 40, first)]))
        out = self.h.find("TODO")
        self.assertEqual([(x["path"], x["line"], x["text"], x["identical_places"]) for x in out["shown"]],
                         [("a.py", 5, "TODO a TODO", 2), ("a.py", 35, "TODO a TODO", 2), ("a.py", 60, "TODO a TODO", 1)])
        self.assertEqual(out["places_in_all"], 5)
        one = self.h.find("TODO", limit=1)
        self.assertEqual((one["places_in_all"], len(one["shown"])), (5, 1))
        self.assertEqual([x["line"] for x in self.h.find("x4\nTODO")["shown"]], [4])
        self.assertEqual(self.h.find("a.py")["places_in_all"], 0)             # the path is not text of the file
        self.assertEqual(self.h.find("")["places_in_all"], 110)

    def test_a_large_corpus_is_listed_once_until_it_changes(self):
        """F138"""
        put(self.h, *((f"f{i}.py", [(1, 1, f"value_{i} = {i}")]) for i in range(30)))
        with mock.patch.object(holder, "CANDIDATES", 10), mock.patch.object(holder, "TABLE_CHUNKS", 20), \
                mock.patch.object(holder.mp, "implementation", side_effect=holder.mp.implementation) as asked:
            first = self.h.ranked("value_3", 4000, True)
            self.assertEqual(asked.call_count, 30)
            self.assertEqual(self.h.ranked("value_3", 4000, True), first)
            self.assertEqual(asked.call_count, 30)
            put(self.h, ("new.py", [(1, 1, "value_new = 1")]))
            self.assertEqual(self.h.ranked("value_3", 4000, True)["searched"], 31)

    def test_an_edit_costs_counting_the_words_of_its_own_chunks(self):
        """F139"""
        put(self.h, *((f"f{i}.py", [(1, 1, f"value_{i} = {i}")]) for i in range(30)))
        counted, words = [], holder.mp.words

        def spy(text):
            counted.append(text)
            return words(text)
        with mock.patch.object(holder.mp, "words", spy):
            self.h.ranked("value_3", 4000)
            self.assertEqual(len(counted), 31)                                # each chunk and the question
            put(self.h, ("new.py", [(1, 1, "value_new = 1")]))
            counted.clear()
            self.h.ranked("value_3", 4000)
        self.assertEqual(len(counted), 2)

    def test_a_batch_ends_at_its_size_in_bytes(self):
        """F140"""
        self.h.ranked = lambda *a: {"chunks": [["a.py", 1, 1, "\u4e2d" * 40]]}
        with mock.patch.object(holder.mp, "BATCH_BYTES", 100):
            self.assertEqual(len(self.h.ranked_many(["q"] * 4, 10)["answers"]), 1)      # 120 bytes, 40 characters

    def test_copies_says_when_it_cannot_tell(self):
        """F141"""
        with tempfile.TemporaryDirectory() as folder:
            self.h.root = Path(folder)
            for name in ("a.py", "b.py"):
                write(self.h.root / name, "x = 1\n")
            stamps = {n: (s.st_size, s.st_mtime_ns) for n in ("a.py", "b.py") for s in [(self.h.root / n).stat()]}
            self.h.copy_stamps, self.h.copies = stamps, {n: ["a.py", "b.py"] for n in stamps}
            sure = self.h.copies_of("a.py")
            self.assertEqual((sure["identical_files"], sure["shown"]), (1, ["b.py"]))
            self.assertIn("as fresh as that index", sure["note"])
            write(self.h.root / "a.py", "x = 12\n")
            unsure = self.h.copies_of("a.py")
            self.assertEqual((unsure["identical_files"], unsure["shown"]), (0, []))
            self.assertIn("no current hash", unsure["note"])


@unittest.skipIf(holder is None, "holder needs numpy")
class ServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.live = Path(self.tmp.name) / "LIVE.json"
        self.h = h = bare(self.tmp.name)
        h.asked, h.device, h.gpu, h.gpu_used, h.load_seconds = 0, "cpu", None, time.monotonic(), 0.0
        h.gpu_load_seconds, h.gpu_releases, h.embedding = [], 0, None
        self.out = io.StringIO()

    def args(self, **more):
        return SimpleNamespace(**{**dict(root=self.tmp.name, index=self.tmp.name, model="m", count=None, every=0, ram_mb=3000, port=0,
                                         gpu_idle=0, card_timeout=60, reserve=False), **more})

    def start(self):
        """Run holder.start in a thread; self.ended says how it ended."""
        self.ended = []

        def run():
            try:
                holder.start(self.args())
                self.ended.append("clean")
            except BaseException as exc:
                self.ended.append(exc)
        for p in (mock.patch.object(holder, "Held", lambda *x, **k: self.h), mock.patch("sys.stdout", self.out), mock.patch("sys.stderr", self.out)):
            p.start()
            self.addCleanup(p.stop)
        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        end = time.monotonic() + 10
        while "LIVE:" not in self.out.getvalue() and time.monotonic() < end:
            time.sleep(0.01)
        self.note = json.loads(self.live.read_text(encoding="utf-8"))
        self.addCleanup(self.stop)

    def post(self, path, body=b"{}", headers=(), timeout=5):
        c = http.client.HTTPConnection("127.0.0.1", self.note["port"], timeout=timeout)
        with contextlib.closing(c):
            c.request("POST", path, body, {"X-Token": self.note["token"], **dict(headers)})
            r = c.getresponse()
            return r.status, json.loads(r.read())

    def stop(self):
        if self.thread.is_alive():
            self.post("/stop")
            self.thread.join(10)

    def test_an_internal_error_is_answered(self):
        """F144"""
        self.start()
        self.h.ranked = mock.Mock(side_effect=RuntimeError("the card is out of memory"))
        code, out = self.post("/chunks", b'{"report": "x", "max_bytes": 100}')
        self.assertEqual((code, out), (500, {"error": "RuntimeError: the card is out of memory"}))
        self.assertEqual(self.post("/chunks", b'{"report": "x", "max_bytes": Infinity}')[0], 400)

    def test_a_negative_length_is_refused_at_once(self):
        """F143"""
        self.start()
        self.assertEqual(self.post("/status", b"", {"Content-Length": "-1"}, timeout=3)[0], 400)

    def test_a_port_in_use_ends_the_start_before_the_index_is_loaded(self):
        """F145"""
        with socket.socket() as other, mock.patch.object(holder, "Held") as held, contextlib.redirect_stderr(self.out):
            other.bind(("127.0.0.1", 0))
            other.listen()
            held.side_effect = AssertionError("the index was loaded")
            with self.assertRaises(SystemExit) as end:
                holder.start(self.args(port=other.getsockname()[1]))
        self.assertEqual(end.exception.code, holder.CANNOT_START)
        self.assertIn("cannot start", self.out.getvalue())
        self.assertFalse(self.live.exists())

    def test_a_fixed_port_can_be_used_again_at_once(self):
        """keep starts the holder again within seconds, while Windows still remembers the old connections."""
        port = 0                                                # the first holder picks it, so no one else can take it before
        for _ in range(2):
            server = holder.listen(port)
            self.addCleanup(server.server_close)
            self.assertIn(port, (0, server.server_address[1]))
            port = server.server_address[1]
            with socket.create_connection(("127.0.0.1", port)) as client:
                server.socket.accept()[0].close()                # the server's side closes first, as after an answer
                client.recv(1)
            server.server_close()

    def test_the_notice_is_private(self):
        """F142: on Windows the mode has no effect, so there only the request for it is checked."""
        modes, real = [], os.open

        def spy(path, flags, mode=0o777, **kw):
            if Path(path).name.startswith("LIVE.json.") and str(path).endswith(".tmp"):
                modes.append(mode)
            return real(path, flags, mode, **kw)
        (Path(self.tmp.name) / "LIVE.json.tmp").write_text("left by a killed holder", encoding="utf-8")
        with mock.patch("os.open", spy):
            self.start()
        self.assertEqual(set(modes), {0o600})
        if os.name != "nt":
            self.assertEqual(self.live.stat().st_mode & 0o777, 0o600)

    def test_a_stop_waits_for_a_write_and_then_allows_no_other(self):
        """F147"""
        order, lock, reached = [], self.h.lock, threading.Event()

        class Watched:
            """The holder's lock; says when the stop asks for it."""
            def acquire(self, *args, **kw):
                if threading.current_thread() is server:
                    reached.set()
                return lock.acquire(*args, **kw)

            def __enter__(self):
                return lock.__enter__()

            def __exit__(self, *exc):
                return lock.__exit__(*exc)

            def __getattr__(self, name):
                return getattr(lock, name)
        self.h.saver.close = lambda: order.append("closed") or reached.set()
        self.start()
        server, self.h.lock = self.thread, Watched()
        with lock:                                              # a re-index is writing to the SSD copy
            self.post("/stop")
            self.assertTrue(reached.wait(30), "the stop reached neither the lock nor the close")
            time.sleep(0.05)                                    # a close that did not wait for the lock would land here
            order.append("written")
        self.thread.join(10)
        self.assertEqual(order, ["written", "closed"])
        self.assertFalse(self.h.lock.acquire(blocking=False))    # a later write would be cut by the end of the process

    def test_a_failed_close_still_ends_as_a_stop(self):
        """F147"""
        self.h.saver.close = mock.Mock(side_effect=OSError("the disk is full"))
        self.start()
        self.stop()
        self.assertEqual(self.ended, ["clean"])
        self.assertFalse(self.live.exists())
        self.assertIn("the disk is full", self.out.getvalue())

    def test_a_stop_leaves_the_notice_of_another_holder(self):
        """F147"""
        self.start()
        self.live.write_text(json.dumps({**self.note, "token": "other"}), encoding="utf-8")
        self.stop()
        self.assertEqual(self.ended, ["clean"])
        self.assertTrue(self.live.exists())

    def test_no_notice_is_written_after_a_force_shut(self):
        """F146: the notice a /refresh was writing came back between its removal and the exit."""
        self.start()
        writing, go, wrote, exiting, seen = threading.Event(), threading.Event(), threading.Event(), threading.Event(), []
        real = holder.replace_file

        def slow(*a):
            writing.set()
            go.wait(5)
            try:
                real(*a)
            finally:
                wrote.set()

        def leave(code):
            exiting.set()
            go.wait(5)
            wrote.wait(5)                                        # however slow the disk: the write this exit raced is over
            seen.append((code, self.live.exists()))
            threading.Event().wait()                             # the real one does not return
        self.h.refresh = lambda **k: {}
        with mock.patch.object(holder, "replace_file", slow), mock.patch("os._exit", leave):
            asked = threading.Thread(target=self.post, args=("/refresh",))
            asked.start()
            self.assertTrue(writing.wait(5))
            self.h.stalled = lambda *a: (1, 1)
            end = time.monotonic() + 10
            while "card stalled" not in self.out.getvalue() and time.monotonic() < end:
                time.sleep(0.01)
            self.assertIn("card stalled", self.out.getvalue())
            # The force shut has begun. One that does not wait for the write is at its exit well within this second,
            # so the write lands after the removal. The holder itself waits two seconds, so not for the exit here.
            exiting.wait(1)
            go.set()
            end = time.monotonic() + 10
            while not seen and time.monotonic() < end:
                time.sleep(0.05)
            asked.join(5)
        self.assertEqual(seen, [(3, False)])


if __name__ == "__main__":
    unittest.main()
