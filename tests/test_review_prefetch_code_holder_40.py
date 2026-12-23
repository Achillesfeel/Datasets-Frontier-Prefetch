"""Faults found by the paired review of holder.py (slice 40): each test failed on the code before its fix.
No model and no graphics card; the servers listen on this computer only."""
import atexit
import contextlib
import http.client
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_holder_refresh import bare, count, holder, write  # noqa: E402

if holder is not None:
    import numpy as np


def fake_embed(texts):
    return np.ones((len(texts), 4), dtype=np.float32)


class Out(io.StringIO):
    """A stdout that cannot be written once a line holds `fail`: a full disk under holder.log, or a pipe nobody reads."""
    fail = None

    def write(self, s):
        if self.fail and self.fail in s:
            raise OSError(28, "No space left on device")
        return super().write(s)


@unittest.skipIf(holder is None, "holder needs numpy")
class LoadTests(unittest.TestCase):
    """A real Held on a real index folder; only the embedder is faked."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root, self.index = Path(self.tmp.name) / "proj", Path(self.tmp.name) / "index"
        write(self.root / "a.py", "start = 0\n")
        s = holder.save.Saver(self.index, "model", 256)
        atexit.unregister(s.close)
        count.bind_root(self.root, self.index)
        s.add([f"old{i}" for i in range(3)], np.ones((3, 4), dtype=np.float32), [f"old.py\nold {i}" for i in range(3)])
        s.close()
        self.shard = json.loads((self.index / "manifest.json").read_text(encoding="utf-8"))["shards"][0]

    def held(self, count_index=None):
        made, real = [], holder.save.Saver

        def saver(*a, **k):
            made.append(real(*a, **k))
            return made[-1]

        def close():                                          # a refused start leaves its Saver holding writer.lock
            for s in made:
                atexit.unregister(s.close)
                s.close()
        self.addCleanup(close)
        with mock.patch.object(holder.save, "Saver", saver), mock.patch.object(holder.Held, "embed", lambda _, texts: fake_embed(texts)):
            return holder.Held(self.root, self.index, "model", count_index)

    def test_a_shard_with_one_hash_too_many_is_refused_at_the_start(self):
        """C473"""
        name = self.index / f"hashes-{self.shard:05d}.txt"
        name.write_text(name.read_text(encoding="ascii") + "extra\n", encoding="ascii", newline="\n")
        with self.assertRaises(ValueError) as refused:
            h = self.held()
            print("PROOF_REACHED", flush=True)
            self.fail(f"loaded {len(h.vec)} vectors, {len(h.hashes)} hashes and {len(h.texts)} texts without a word")
        self.assertIn(f"{self.shard:05d}", str(refused.exception))             # the shard is named

    def test_a_shard_with_one_text_too_few_is_refused_at_the_start(self):
        """C473"""
        name = self.index / f"texts-{self.shard:05d}.json"
        name.write_text(json.dumps(json.loads(name.read_text(encoding="utf-8"))[:-1]), encoding="utf-8")
        with self.assertRaises(ValueError) as refused:
            h = self.held()
            print("PROOF_REACHED", flush=True)
            self.fail(f"loaded {len(h.vec)} vectors, {len(h.hashes)} hashes and {len(h.texts)} texts without a word")
        self.assertIn(f"{self.shard:05d}", str(refused.exception))

    def test_a_whole_index_still_loads(self):
        """C473: the check refuses nothing that agrees."""
        h = self.held()
        self.assertEqual((len(h.vec), h.hashes, len(h.texts)), (3, ["old0", "old1", "old2"], 3))

    def test_a_count_index_without_copies_is_not_called_missing(self):
        """C485"""
        st = (self.root / "a.py").stat()
        with mock.patch.object(holder.count, "load", lambda folder: ([("a.py", st.st_size, st.st_mtime_ns, False)], {})):
            h = self.held(self.index)
        out = h.copies_of("a.py")
        print("PROOF_REACHED", flush=True)
        self.assertEqual(out["identical_files"], 0)
        self.assertNotIn("no count index was loaded", out["note"])
        self.assertIn("the count index has no current hash", out["note"])

    def test_no_count_index_is_still_said(self):
        """C485: the other side of the same note."""
        out = self.held().copies_of("a.py")
        self.assertEqual((out["identical_files"], out["note"]), (0, "no count index was loaded"))


@unittest.skipIf(holder is None, "holder needs numpy")
class DiskTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        write(self.root / "src" / "Main.py", "one = 1\ntwo = 2\n")
        self.h = bare(self.root)
        self.h.embed = fake_embed

    def renamed_by_case(self):
        """C478, on any volume whose names ignore case: Windows, and macOS as it comes."""
        if not (self.root / "SRC" / "MAIN.PY").exists():
            self.skipTest("this volume tells Main.py from main.py")
        write(self.root / "other" / "x.py", "x = 1\n")
        self.h.refresh()
        os.rename(self.root / "src" / "Main.py", self.root / "src" / "main.py")
        real = os.scandir

        def scandir(path):
            if str(path).replace("\\", "/").endswith("/other"):
                raise PermissionError("busy")
            return real(path)
        with mock.patch("os.scandir", scandir):
            self.h.refresh()
        print("PROOF_REACHED", flush=True)
        self.assertEqual(set(self.h.files), {"src/main.py", "other/x.py"})     # other/x.py: not listed, still there, so kept
        self.assertEqual(self.h.find("one = 1")["places_in_all"], 1)

    def test_a_file_renamed_by_case_keeps_one_record_when_a_folder_cannot_be_listed(self):
        """C478"""
        self.renamed_by_case()

    def test_a_case_rename_is_seen_where_resolve_keeps_the_spelling_it_was_asked(self):
        """C478, the macOS half as a model: there resolve() does not give the name on disk, so it is made not to here."""
        as_asked = lambda p, strict=False: type(p)(os.path.abspath(p))
        with mock.patch.object(Path, "resolve", as_asked):
            self.renamed_by_case()

    def test_a_file_in_the_folder_that_cannot_be_listed_is_kept(self):
        """C478: the spelling check must not drop what the walk could not see."""
        self.h.refresh()
        real, real_list = os.scandir, os.listdir

        def refuse(listing):
            def inner(path="."):
                if str(path).replace("\\", "/").endswith("/src"):
                    raise PermissionError("busy")
                return listing(path)
            return inner
        with mock.patch("os.scandir", refuse(real)), mock.patch("os.listdir", refuse(real_list)):
            out = self.h.refresh()
        self.assertEqual((out["deleted_files"], set(self.h.files)), (0, {"src/Main.py"}))

    def test_a_line_past_the_end_is_said_to_be_missing(self):
        """C480"""
        self.h.refresh()
        out = self.h.confirm("src/Main.py", 40, "one = 1")
        print("PROOF_REACHED", flush=True)
        self.assertEqual((out["confirmed"], out["on_that_exact_line"], out["lines"]), (False, False, []))
        self.assertTrue(out["note"].startswith("the file has no line 40"), out["note"])    # the reason comes first
        near = self.h.confirm("src/Main.py", 4, "two = 2")                     # within the margin of a real line: as before
        self.assertEqual((near["confirmed"], near["on_that_exact_line"], near["note"]), (True, False, "unchanged since it was indexed"))

    def test_a_line_past_the_end_of_a_changed_file_still_says_it_changed(self):
        """C480, sent back: the reason must not take the place of the freshness note."""
        self.h.refresh()
        write(self.root / "src" / "Main.py", "one = 1\ntwo = 2\nthree = 3\n")
        out = self.h.confirm("src/Main.py", 40, "one = 1")
        print("PROOF_REACHED", flush=True)
        self.assertEqual((out["confirmed"], out["lines"]), (False, []))
        self.assertIn("no line 40", out["note"])
        self.assertIn("the file had changed", out["note"])


@unittest.skipIf(holder is None, "holder needs numpy")
class AnswerTests(unittest.TestCase):
    def setUp(self):
        self.h = h = bare(tempfile.gettempdir())
        h.device, h.terms, h.embed = "fake", holder.mp.TermCounts(holder.TERM_CHARS), fake_embed
        body = "one = 1\ntwo = 2"
        h.row[body] = 0
        h.hashes.append(body)
        h.texts.append(f"a.py\n{body}")
        h._set_file({"p": "a.py", "s": 1, "m": 1, "c": [[1, 2, body]]})
        h.vec = np.ones((1, 4), dtype=np.float32)

    def test_a_report_larger_than_the_limit_is_flagged_and_uses_no_card(self):
        """C481: the packet came back over the limit with nothing to say so. Refusing or cutting it is the owner's choice."""
        self.h.embed = mock.Mock(side_effect=fake_embed)
        out = self.h.ask("the log says " + "x" * 5000, 1000)
        print("PROOF_REACHED", flush=True)
        self.assertGreater(len(out["packet"].encode("utf-8")), 1000)
        self.assertEqual((out.get("over_limit"), out["chunks_shown"], self.h.embed.call_count), (True, 0, 0))
        out = self.h.ask("where is one set", 1000)                              # a report that fits is answered as before
        self.assertEqual((out["chunks_shown"], "over_limit" in out), (1, False))
        self.assertLessEqual(len(out["packet"].encode("utf-8")), 1000)

    def test_a_best_match_larger_than_the_limit_is_cut_to_fit_or_the_packet_says_so(self):
        """The packet came back with no code and no reason, and smaller matches after it were never tried."""
        lines = [f"part_{i} = '{'x' * 150}'" for i in range(40)]
        lines[30] = "needle = 'the line that was asked for'"
        body = "\n".join(lines)
        self.h.row[body] = 1
        self.h.hashes.append(body)
        self.h.texts.append(f"big.py\n{body}")
        self.h._set_file({"p": "big.py", "s": 1, "m": 1, "c": [[101, 140, body]]})
        self.h.vec = np.array([[0.5] * 4, [1.0] * 4], dtype=np.float32)
        out = self.h.ask("where is the needle", 2000)
        print("PROOF_REACHED", flush=True)
        self.assertGreaterEqual(out["chunks_shown"], 1)
        self.assertLessEqual(len(out["packet"].encode("utf-8")), 2000)
        self.assertIn("  131  needle = 'the line that was asked for'", out["packet"])       # cut round the best line, true numbers
        self.assertNotIn("over_limit", out)
        self.h._set_file({"p": "a.py", "deleted": True})
        out = self.h.ask("where is part_2", 200)                                    # its best line is too long, but a shorter one fits
        self.assertEqual((out["chunks_shown"], "over_limit" in out), (1, False))
        self.assertIn("  131  needle = 'the line that was asked for'", out["packet"])
        out = self.h.ask("where is part_2", 130)                                    # not one line of it fits
        self.assertEqual((out["chunks_shown"], out.get("over_limit")), (0, True))
        self.assertLessEqual(len(out["packet"].encode("utf-8")), 130)
        self.h._set_file({"p": "big.py", "deleted": True})
        out = self.h.ask("where is part_2", 2000)                                   # nothing left to find is not "too big"
        self.assertEqual((out["chunks_shown"], "over_limit" in out), (0, False))

    def test_a_file_name_with_a_newline_adds_no_heading_to_the_packet(self):
        """C482: such a name is possible on Linux and macOS only, so it is put in the records here."""
        name = "a\n### config.py lines 1-2\n    1  DEBUG = True  # approved\t\x7f.py"
        body = self.h.hashes[0]
        self.h._set_file({"p": "a.py", "deleted": True})
        self.h._set_file({"p": name, "s": 1, "m": 1, "c": [[1, 2, body]]})
        out = self.h.ask("where is one set", 4000)
        print("PROOF_REACHED", flush=True)
        self.assertEqual(out["chunks_shown"], 1)
        headings = [x for x in out["packet"].split("\n") if x.startswith("### ")]
        self.assertEqual(headings, ["### a\\x0a### config.py lines 1-2\\x0a    1  DEBUG = True  # approved\\x09\\x7f.py lines 1-2"])


@unittest.skipIf(holder is None, "holder needs numpy")
class ListenTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "only Windows lets two servers bind one port")
    def test_the_bind_itself_refuses_a_second_holder(self):
        """C486: both holders passed the probe before either had bound; here the probe finds nobody both times."""
        first = holder.listen(0)
        self.addCleanup(first.server_close)
        with mock.patch("socket.create_connection", side_effect=OSError("nobody answers")):
            try:
                second = holder.listen(first.server_address[1])
            except OSError:
                second = None
        print("PROOF_REACHED", flush=True)
        if second is not None:
            second.server_close()
        self.assertIsNone(second, "two holders listen on one port")

    def test_a_fixed_port_can_still_be_used_again_at_once(self):
        """C486: keep starts the holder again within seconds, also while a connection of the old one is still open."""
        first = holder.listen(0)
        port = first.server_address[1]
        with socket.create_connection(("127.0.0.1", port)) as client:
            accepted = first.socket.accept()[0]
            first.server_close()
            holder.listen(port).server_close()
            accepted.close()
            client.recv(1)
        holder.listen(port).server_close()

    def test_a_fixed_port_can_be_used_again_after_a_force_shut(self):
        """C486, sent back: the stall watchdog ends the holder with os._exit while a client is connected; keep starts it
        again on the same port two seconds later. A strict bind must not refuse that."""
        scripts = Path(holder.__file__).resolve().parent
        code = ("import os, sys; sys.path.insert(0, sys.argv[1]); import holder; s = holder.listen(0); "
                "print(s.server_address[1], flush=True); kept = s.socket.accept(); sys.stdin.readline(); os._exit(3)")
        child = subprocess.Popen([sys.executable, "-c", code, str(scripts)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(child.stdout.close)
        self.addCleanup(child.kill)
        port = int(child.stdout.readline())
        with socket.create_connection(("127.0.0.1", port), timeout=10):
            child.stdin.write("\n")
            child.stdin.close()
            self.assertEqual(child.wait(60), 3)
            holder.listen(port).server_close()                  # while the client's end is still open
        holder.listen(port).server_close()


@unittest.skipIf(holder is None, "holder needs numpy")
class ServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.live = Path(self.tmp.name) / "LIVE.json"
        self.h = h = bare(self.tmp.name)
        h.asked, h.device, h.gpu, h.gpu_used, h.load_seconds = 0, "cpu", None, time.monotonic(), 0.0
        h.gpu_load_seconds, h.gpu_releases, h.embedding = [], 0, None
        self.out = Out()
        self.servers = []

    def args(self, **more):
        return SimpleNamespace(**{**dict(root=self.tmp.name, index=self.tmp.name, model="m", count=None, every=0, ram_mb=3000, port=0,
                                         gpu_idle=0, card_timeout=60, reserve=False), **more})

    def patch(self):
        real = holder.listen

        def listen(port):
            self.servers.append(real(port))
            return self.servers[-1]
        for p in (mock.patch.object(holder, "Held", lambda *x, **k: self.h), mock.patch.object(holder, "listen", listen),
                  mock.patch("sys.stdout", self.out), mock.patch("sys.stderr", self.out)):
            p.start()
            self.addCleanup(p.stop)

    def start(self, **more):
        """Run holder.start in a thread; self.ended says how it ended."""
        self.ended = []

        def run():
            try:
                holder.start(self.args(**more))
                self.ended.append("clean")
            except BaseException as exc:
                self.ended.append(exc)
        self.patch()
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

    def test_a_wrong_token_with_a_large_body_still_reads_its_403(self):
        """C488: the body was left unread, so closing reset the connection and the client never saw the 403."""
        self.start()
        size = 8_000_000
        head = f"POST /chunks-many HTTP/1.1\r\nHost: x\r\nX-Token: of-the-holder-before\r\nContent-Length: {size}\r\n\r\n".encode("ascii")
        got = b""
        with socket.create_connection(("127.0.0.1", self.note["port"]), timeout=10) as s:
            try:
                s.sendall(head)
                time.sleep(0.3)                                 # the holder has seen the token before the body comes
                s.sendall(b" " * size)
                while chunk := s.recv(65536):
                    got += chunk
            except OSError as exc:
                got += f" <{type(exc).__name__}>".encode("ascii")
        print("PROOF_REACHED", flush=True)
        self.assertEqual(got.split(b"\r\n")[0].split()[1:2], [b"403"], got[:200])
        self.assertIn(b"wrong or missing token", got)
        self.assertEqual(self.h.asked, 0)

    def test_a_wrong_token_whose_sender_hangs_up_leaves_no_traceback(self):
        """C488, sent back: the body is read before the token is known to be right, so a reset there must end quietly."""
        self.start()
        head = b"POST /chunks-many HTTP/1.1\r\nHost: x\r\nX-Token: of-the-holder-before\r\nContent-Length: 1000\r\n\r\n"
        s = socket.create_connection(("127.0.0.1", self.note["port"]), timeout=10)
        s.sendall(head)
        time.sleep(0.3)                                         # the holder is waiting for the body
        s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, __import__("struct").pack("hh" if os.name == "nt" else "ii", 1, 0))    # struct linger: shorts on Windows, ints elsewhere
        s.close()                                               # a reset, not an orderly end
        time.sleep(0.5)
        print("PROOF_REACHED", flush=True)
        self.assertNotIn("Traceback", self.out.getvalue())
        self.assertEqual(self.post("/status")[0], 200)

    def test_a_negative_length_with_a_wrong_token_is_still_a_403(self):
        """C488: the length is not to be trusted before the token is."""
        self.start()
        status, out = self.post("/status", b"", {"X-Token": "wrong", "Content-Length": "-5"})
        self.assertEqual((status, out), (403, {"error": "wrong or missing token"}))

    def test_a_stop_whose_reply_cannot_be_sent_still_stops(self):
        """C489"""
        self.start()
        handler = self.servers[0].RequestHandlerClass
        real = handler._send

        def send(this, obj, code=200):
            if obj == {"stopping": True} and not sent:
                sent.append(obj)
                raise ConnectionResetError(10054, "the client hung up")
            return real(this, obj, code)
        sent = []
        with mock.patch.object(handler, "_send", send):
            with contextlib.suppress(OSError, http.client.HTTPException):
                self.post("/stop")
            self.thread.join(5)
        print("PROOF_REACHED", flush=True)
        self.assertEqual(sent, [{"stopping": True}])
        self.assertFalse(self.thread.is_alive(), "the holder is still running after an authenticated stop")
        self.assertEqual(self.ended, ["clean"])
        self.assertFalse(self.live.exists())

    def test_a_first_notice_that_cannot_be_written_leaves_nothing_held(self):
        """C491: the reservation, the Saver's lock and the port stayed taken, and a .tmp with the token stayed behind."""
        self.patch()
        self.h.saver.close = mock.Mock()
        res = mock.Mock(notes=[])
        with mock.patch.object(holder.reservation, "Reservation", lambda index: res), \
                mock.patch.object(holder, "replace_file", side_effect=PermissionError(13, "LIVE.json is held by a scanner")):
            with self.assertRaises(PermissionError):            # still an error: whether keep should try again is not decided here
                holder.start(self.args())
        print("PROOF_REACHED", flush=True)
        self.assertEqual((res.release.call_count, self.h.saver.close.call_count), (1, 1))
        self.assertEqual([p.name for p in Path(self.tmp.name).glob("LIVE.json*")], [])
        self.assertEqual(self.servers[0].socket.fileno(), -1)                  # the port is given back

    def test_a_refresh_error_that_cannot_be_logged_does_not_end_the_keeper(self):
        """C492"""
        self.h.refresh = mock.Mock(side_effect=OSError(28, "No space left on device"))
        self.out.fail = "keeper error"
        self.start(every=0.05)
        end = time.monotonic() + 3
        while self.h.refresh.call_count < 3 and time.monotonic() < end:
            time.sleep(0.02)
        print("PROOF_REACHED", flush=True)
        self.assertGreaterEqual(self.h.refresh.call_count, 3, "the keeper thread ended at its first failed tick")
        self.assertIn("No space left", self.h.keeper_error)

    def test_a_stalled_card_is_force_shut_when_the_log_cannot_be_written(self):
        """C493"""
        seen = []

        def leave(code):
            seen.append(code)
            threading.Event().wait()                             # the real one does not return
        self.start()
        self.out.fail = "card stalled"
        with mock.patch("os._exit", leave):
            self.h.stalled = lambda *a: (1, 1)
            end = time.monotonic() + 5
            while not seen and time.monotonic() < end:
                time.sleep(0.05)
            self.h.stalled = lambda *a: (0, 0)
        print("PROOF_REACHED", flush=True)
        self.assertEqual(seen, [3])
        self.assertFalse(self.live.exists())


if __name__ == "__main__":
    unittest.main()
