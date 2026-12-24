"""Tests for bridge.py. Offline."""
import contextlib
import errno
import functools
import io
import json
import os
import runpy
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

import pytest

import bridge

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts"
BRIDGE = Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts" / "bridge.py"
TEXT = "go here → then there — done"


ANSWERS = {
    "/confirm": {"confirmed": True, "on_that_exact_line": True, "note": "ok", "lines": [[3, TEXT]]},
    "/lines": {"note": "ok", "lines": [[3, TEXT]]},
    "/find": {"places_in_all": 1, "shown": [{"path": "a.md", "line": 3, "text": TEXT, "identical_places": 1}]},
    "/ask": {"packet": "# packet\n" + TEXT + "\n"},
    "/copies": {"path": "a.md", "copies": [TEXT]},
}


def pipe_encoding():
    # What a child started as the page says gives a piped stdout before the bridge changes it.
    r = subprocess.run([sys.executable, "-I", "-B", "-c", "import sys; print(sys.stdout.encoding)"],
                       capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
    return r.stdout.decode("ascii", "replace").strip()


@functools.lru_cache(maxsize=None)
def pipe_holds_every_text():
    try:
        # All the stand-in sends, not the arrow alone: one character the pipe lacks is enough for the fault.
        (TEXT + json.dumps(ANSWERS, ensure_ascii=False)).encode(pipe_encoding())
    except (UnicodeEncodeError, LookupError):     # an unknown name: run the tests
        return False
    return True


class Holder(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.path not in ANSWERS:
            body = ("refused: " + TEXT).encode("utf-8")
            self.send_response(403)
        else:
            body = json.dumps(ANSWERS[self.path], ensure_ascii=False).encode("utf-8")
            self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class BridgeOutputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), Holder)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.tmp = tempfile.TemporaryDirectory()
        Path(cls.tmp.name, "LIVE.json").write_text(json.dumps({"port": cls.server.server_port, "token": "t"}), encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def run_bridge(self, *args):
        r = subprocess.run([sys.executable, "-I", "-B", str(BRIDGE), self.tmp.name, *args],
                           capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
        return r.returncode, r.stdout.decode("utf-8"), r.stderr.decode("utf-8", "replace")

    def needs_a_pipe_that_lacks_a_character(self):
        if pipe_holds_every_text():
            self.skipTest("a pipe here can hold every character sent, so this passes without the fix: it needs a code page such as cp1252")

    def check(self, *args):
        self.needs_a_pipe_that_lacks_a_character()
        code, out, err = self.run_bridge(*args)
        self.assertEqual(code, 0, f"exit {code}\nstdout:\n{out}\nstderr:\n{err}")
        self.assertIn("→", out)
        self.assertIn("—", out)
        self.assertNotIn("bridge.py INDEX status", out)   # the usage text
        return out

    def test_confirm_prints_an_arrow_and_a_long_dash(self):
        out = self.check("confirm", "a.md", "3", "go here")
        self.assertTrue(out.startswith("CONFIRMED on that exact line"))

    def test_lines(self):
        self.check("lines", "a.md", "3", "3")

    def test_find(self):
        self.check("find", "go here")

    def test_ask(self):
        self.check("ask", "where does it go")

    def test_copies(self):
        # copies prints JSON, which escapes the characters; it must still exit 0 and keep them.
        code, out, err = self.run_bridge("copies", "a.md")
        self.assertEqual(code, 0, f"exit {code}\nstdout:\n{out}\nstderr:\n{err}")
        self.assertEqual(json.loads(out)["copies"], [TEXT])

    def test_a_refusal_holding_an_arrow_is_printed(self):
        # The stand-in refuses /stop with 403 and an arrow in its text: exit 4, the text printed whole.
        self.needs_a_pipe_that_lacks_a_character()
        code, out, err = self.run_bridge("stop")
        self.assertEqual(code, 4, f"stdout:\n{out}\nstderr:\n{err}")
        self.assertIn(TEXT, out)

    def test_a_bad_line_number_is_still_bad_usage(self):
        code, out, _ = self.run_bridge("lines", "a.md", "x", "3")
        self.assertEqual(code, 2)
        self.assertIn("bridge.py INDEX status", out)


def test_holder_answer_not_usage(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("PREFETCH_LIVE", raising=False)
    monkeypatch.setattr(bridge, "utf8_out", lambda: None)
    # a holder of another version: rows of three values, not (n, s)
    monkeypatch.setattr(bridge, "call", lambda index, path, payload: {"note": "ok", "lines": [[3, "text", "extra"]]})

    code = bridge.main([str(tmp_path), "lines", "a.md", "1", "5"])
    out = capsys.readouterr().out
    assert code == 4, f"a malformed holder answer was reported as exit {code}"
    assert "unexpected answer from the holder" in out
    assert "bridge.py INDEX status" not in out      # the usage text must not hide the cause

    # a mistyped number is still bad usage: usage text, exit 2
    code = bridge.main([str(tmp_path), "lines", "a.md", "one", "5"])
    out = capsys.readouterr().out
    assert code == 2
    assert "bridge.py INDEX status" in out


def test_flag_like_text_after_leading_flag_pairs(tmp_path, monkeypatch):
    sent = []

    def fake_call(index, path, payload):
        sent.append((path, payload))
        return {"packet": "held text\n", "bytes": 10}

    monkeypatch.setattr(bridge, "call", fake_call)
    monkeypatch.setattr(bridge, "utf8_out", lambda: None)
    monkeypatch.chdir(tmp_path)         # a stray output file would land here

    # arguments after `ask`, then the text, the size and the files they must give
    good = [
        # the text is last; a lone last argument is always the text
        (["--max-bytes", "9", "--out"], "--out", 9, []),
        (["--out", "f", "--max-bytes"], "--max-bytes", 24000, ["f"]),
        (["--out", "f", "--max-bytes", "9", "--out"], "--out", 9, ["f"]),
        # flags on both sides of the text
        (["--max-bytes", "9", "--out", "--out", "f"], "--out", 9, ["f"]),
        (["--out", "f", "--out", "--max-bytes", "9"], "--out", 9, ["f"]),
        (["--max-bytes", "9", "--max-bytes", "--out", "f"], "--max-bytes", 9, ["f"]),
        # plain texts and a text that comes first
        (["--max-bytes", "9", "--out", "f", "why"], "why", 9, ["f"]),
        (["--out", "f", "why", "--max-bytes", "9"], "why", 9, ["f"]),
        (["--out", "--max-bytes", "9"], "--out", 9, []),
    ]
    for args, text, size, files in good:
        sent.clear()
        assert bridge.main(["IDX", "ask"] + args) == 0, args
        assert sent == [("/ask", {"report": text, "max_bytes": size})], args
        assert [p.name for p in tmp_path.iterdir()] == files, args
        for p in tmp_path.iterdir():
            p.unlink()

    # still bad usage: nothing is asked and nothing is written
    sent.clear()
    for args in (["why", "--out"], ["--max-bytes", "9", "why", "--out"], ["--out", "f", "why", "more"]):
        assert bridge.main(["IDX", "ask"] + args) == 2, args
    assert sent == [] and list(tmp_path.iterdir()) == []


def test_out_write_error_exits_2(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(bridge, "utf8_out", lambda: None)
    monkeypatch.setattr(bridge, "call", lambda index, path, payload: {"packet": "a\nb\n", "bytes": 4})

    # An --out path that cannot be written: a one-line note and exit 2, not a traceback.
    bad = tmp_path / "no_such_dir" / "packet.md"
    code = bridge.main([str(tmp_path), "ask", "plain words", "--out", str(bad)])
    printed = capsys.readouterr().out
    assert code == 2
    assert "--out" in printed and "packet.md" in printed
    assert not bad.exists()

    # A writable path still gets the packet with LF line endings and exit 0.
    good = tmp_path / "packet.md"
    code = bridge.main([str(tmp_path), "ask", "plain words", "--out", str(good)])
    printed = capsys.readouterr().out
    assert code == 0
    assert good.read_bytes() == b"a\nb\n"
    assert '"bytes": 4' in printed and "packet" not in printed


def test_ask_out_lone_surrogate(tmp_path, monkeypatch):
    # The holder's JSON carried a \udc80 escape, so the packet holds a lone surrogate after json.loads.
    packet = "before \udc80 after\n"
    monkeypatch.setattr(bridge, "call", lambda index, path, payload: {"packet": packet, "files": 1})
    monkeypatch.setattr(bridge, "utf8_out", lambda: None)
    out = tmp_path / "p.md"
    code = bridge.main([str(tmp_path), "ask", "plain words", "--out", str(out)])
    assert code == 0, "a valid ask --out command must not be reported as bad usage"
    assert out.read_bytes() == b"before ? after\n"


PACKET = "# packet\ngo here \u2192 then there\n"


def test_ask_out_writes_on_python_before_310(tmp_path, monkeypatch, capsys):
    # Python 3.8 and 3.9 (Ubuntu 20.04, Debian 11, stock macOS): Path.write_text has no newline= argument.
    def old_write_text(self, data, encoding=None, errors=None):
        with self.open("w", encoding=encoding, errors=errors) as f:
            return f.write(data)

    monkeypatch.setattr(Path, "write_text", old_write_text)
    monkeypatch.setattr(bridge, "utf8_out", lambda: None)
    monkeypatch.setattr(bridge, "call", lambda index, path, payload: {"packet": PACKET, "files": 1})
    target = tmp_path / "packet.md"

    code = bridge.main([str(tmp_path), "ask", "where is retry handled", "--out", str(target)])

    assert code == 0
    assert target.read_bytes() == PACKET.encode("utf-8")      # UTF-8, and \n stays \n on every system
    assert json.loads(capsys.readouterr().out) == {"files": 1}


BODY = json.dumps({"packet": "# packet\n" + "line\n" * 50000}).encode("utf-8")
ANSWER = b"HTTP/1.0 200 OK\r\nContent-Length: " + str(len(BODY)).encode("ascii") + b"\r\n\r\n" + BODY


class Sock:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def sendall(self, data):
        pass

    def makefile(self, mode):
        return io.BytesIO(ANSWER)


class ClosedPipe:
    """Stands in for stdout after the reader has gone: what Linux and macOS give once `head` exits."""
    def __init__(self, fd):
        self.fd = fd

    def write(self, text):
        raise BrokenPipeError(32, "Broken pipe")

    def flush(self):
        raise BrokenPipeError(32, "Broken pipe")

    def fileno(self):
        return self.fd


def test_reader_closes_pipe_early(tmp_path, monkeypatch):
    (tmp_path / "LIVE.json").write_text(json.dumps({"port": 9, "token": "t"}), encoding="utf-8")
    fd = os.open(str(tmp_path / "pipe.txt"), os.O_WRONLY | os.O_CREAT)
    monkeypatch.setattr("socket.create_connection", lambda *a, **k: Sock())
    monkeypatch.setattr(sys, "argv", [str(BRIDGE), str(tmp_path), "ask", "plain words"])
    monkeypatch.setattr(sys, "stdout", ClosedPipe(fd))
    try:
        with pytest.raises(SystemExit) as done:      # before the fix BrokenPipeError came out here instead
            runpy.run_path(str(BRIDGE), run_name="__main__")
        os.write(fd, b"late")                        # stdout now points at the null device
    finally:
        os.close(fd)
    assert done.value.code == 0
    assert (tmp_path / "pipe.txt").stat().st_size == 0


def ask_refresh(tmp_path, capsys, port=1):
    (tmp_path / "LIVE.json").write_text(json.dumps({"port": port, "token": "t"}), encoding="utf-8")
    with pytest.raises(SystemExit) as stop:
        bridge.main([str(tmp_path), "refresh"])
    assert stop.value.code == 3
    return json.loads(capsys.readouterr().out)


def test_connected_but_no_answer_in_time_is_busy(tmp_path, capsys, monkeypatch):
    real = socket.create_connection
    monkeypatch.setattr(bridge.socket, "create_connection", lambda address, timeout=None: real(address, timeout=0.5))
    server = socket.socket()
    try:
        server.bind(("127.0.0.1", 0))
        server.listen(5)        # the connection is made, and no answer ever comes
        out = ask_refresh(tmp_path, capsys, server.getsockname()[1])
    finally:
        server.close()
    assert out["live"] is True
    assert out["busy"] is True
    assert "still working" in out["note"]
    assert "ask again" in out["note"]


@pytest.mark.parametrize("error", [ConnectionRefusedError("refused"), socket.timeout("timed out")])
def test_no_connection_is_not_live(tmp_path, capsys, monkeypatch, error):
    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(bridge.socket, "create_connection", fail)
    out = ask_refresh(tmp_path, capsys)
    assert out["live"] is False
    assert "busy" not in out
    assert "the holder does not answer" in out["note"]


def test_reset_connection_is_not_live(tmp_path, capsys, monkeypatch):
    class Reset:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def sendall(self, data):
            raise ConnectionResetError("reset")

    monkeypatch.setattr(bridge.socket, "create_connection", lambda *args, **kwargs: Reset())
    out = ask_refresh(tmp_path, capsys)
    assert out["live"] is False
    assert "busy" not in out
    assert "the holder does not answer" in out["note"]


def test_docstring_tells_of_busy():
    assert '"busy": true' in bridge.__doc__


def status_note(index, capsys):
    with pytest.raises(SystemExit) as stop:
        bridge.main([str(index), "status"])
    assert stop.value.code == 3
    out = json.loads(capsys.readouterr().out)
    assert out["live"] is False
    return out["note"]


@pytest.mark.parametrize("port", ["Infinity", "1e999"])
def test_infinite_port_is_not_usable(tmp_path, capsys, port):
    (tmp_path / "LIVE.json").write_text('{"port": ' + port + ', "token": "t"}', encoding="utf-8")
    assert "LIVE.json is there but not usable: OverflowError" in status_note(tmp_path, capsys)


@pytest.mark.parametrize("body, missing", [(b"not json", 0), (b'{"a": 1', 5)])
def test_unreadable_answer_is_not_called_silence(tmp_path, capsys, body, missing):
    class Holder(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Length", str(len(body) + missing))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Holder)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        live = {"port": server.server_address[1], "token": "t"}
        (tmp_path / "LIVE.json").write_text(json.dumps(live), encoding="utf-8")
        note = status_note(tmp_path, capsys)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    assert "no usable answer came from the holder" in note
    assert "does not answer" not in note


def test_failed_connection_keeps_its_message(tmp_path, capsys, monkeypatch):
    def refuse(*args):
        raise ConnectionRefusedError("refused")

    monkeypatch.setattr(bridge, "post", refuse)
    (tmp_path / "LIVE.json").write_text('{"port": 1, "token": "t"}', encoding="utf-8")
    assert "the holder does not answer: refused" in status_note(tmp_path, capsys)


ANSWERS_BRIDGE = SCRIPTS / "bridge.py"
OLD = b"# the packet from the last good run\n"
NEW = "# packet\n" + "line\n" * 2000


def run_main(answer, *args):
    """(exit code, what was printed) with the holder's answer given."""
    shown = io.StringIO()
    with mock.patch.object(bridge, "utf8_out", lambda: None), mock.patch.object(bridge, "call", lambda index, path, payload: answer):
        with contextlib.redirect_stdout(shown):
            code = bridge.main(["index", *args])
    return code, shown.getvalue()


class AnAnswerOfTheWrongShapeIsExit4(unittest.TestCase):
    VERBS = (("confirm", "a.md", "3", "text"), ("lines", "a.md", "1", "5"), ("find", "text"), ("ask", "plain words"))

    def refused(self, answer, *args):
        try:
            code, out = run_main(answer, *args)
        except Exception as exc:        # the fault: a traceback and exit 1
            self.fail(f"{args[0]} with the answer {answer!r} raised {type(exc).__name__}: {exc}")
        self.assertEqual(code, 4, out)
        self.assertIn("unexpected answer from the holder", out)
        return out

    def test_a_list_or_null_answer_is_a_traceback(self):
        for args in self.VERBS:
            for answer in ([], None, "text", 7):
                with self.subTest(verb=args[0], answer=answer):
                    self.refused(answer, *args)

    def test_a_find_answer_without_its_keys_is_a_traceback(self):
        hit = {"path": "a.md", "line": 3, "text": "x", "identical_places": 1}
        for answer in ({"error": "no such index"},                          # an error object sent with status 200
                       {"shown": [hit]},
                       {"places_in_all": 1},
                       {"places_in_all": 1, "shown": [{k: v for k, v in hit.items() if k != "identical_places"}]},
                       {"places_in_all": 1, "shown": [dict(hit, identical_places="many")]},
                       {"places_in_all": 1, "shown": None},
                       {"places_in_all": 1, "shown": ["a.md:3"]}):
            with self.subTest(answer=answer):
                out = self.refused(answer, "find", "text")
                self.assertNotIn("places in all", out)      # no first line of a list that then stops

    def test_the_note_names_what_was_missing(self):
        self.assertIn("places_in_all", self.refused({"shown": []}, "find", "text"))

    def test_a_whole_find_answer_is_still_printed(self):
        answer = {"places_in_all": 3, "shown": [{"path": "a.md", "line": 3, "text": "x", "identical_places": 1},
                                                {"path": "b.md", "line": 9, "text": "x", "identical_places": 2}]}
        code, out = run_main(answer, "find", "x")
        self.assertEqual(code, 0)
        self.assertEqual(out, "3 places in all; showing 2 distinct\na.md:3  x\nb.md:9  x   (2 identical places)\n")


class HalfWritten:
    """A file that takes half of the text and then fails, as a full disk or a cloud folder does."""
    def __init__(self, f, error):
        self.f, self.error = f, error

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.f.close()
        return False

    def write(self, text):
        self.f.write(text[:len(text) // 2])
        self.f.flush()
        raise self.error


class AFailedOutWriteKeepsTheEarlierPacket(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.out = self.folder / "packet.md"
        self.out.write_bytes(OLD)

    def ask(self, error=None):
        failing = lambda *a, **k: HalfWritten(open(*a, **k), error)
        with mock.patch.object(bridge, "open", failing, create=True) if error else contextlib.nullcontext():
            return run_main({"packet": NEW, "files": 1}, "ask", "plain words", "--out", str(self.out))

    def test_a_full_disk_leaves_half_a_packet_in_place_of_the_old_one(self):
        code, out = self.ask(OSError(errno.ENOSPC, "No space left on device"))
        self.assertEqual(code, 2, out)
        self.assertIn("cannot write --out", out)
        self.assertEqual(self.out.read_bytes(), OLD)
        self.assertEqual(os.listdir(self.folder), ["packet.md"])      # and nothing half written beside it

    def test_ctrl_c_during_the_write_leaves_half_a_packet(self):
        with self.assertRaises(KeyboardInterrupt):
            self.ask(KeyboardInterrupt())
        self.assertEqual(self.out.read_bytes(), OLD)
        self.assertEqual(os.listdir(self.folder), ["packet.md"])

    def test_a_good_write_replaces_the_packet_and_leaves_nothing_else(self):
        code, out = self.ask()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.out.read_bytes(), NEW.encode("utf-8"))
        self.assertEqual(os.listdir(self.folder), ["packet.md"])

    def test_a_first_write_that_fails_leaves_no_file(self):
        self.out.unlink()
        code, out = self.ask(OSError(errno.ENOSPC, "No space left on device"))
        self.assertEqual(code, 2, out)
        self.assertEqual(os.listdir(self.folder), [])

    def test_the_null_device_is_still_a_place_to_write(self):
        # Guard for the fix, not for the fault: nothing can be renamed onto a device.
        code, out = run_main({"packet": NEW, "files": 1}, "ask", "plain words", "--out", os.devnull)
        self.assertEqual(code, 0, out)
        self.assertEqual(os.listdir(self.folder), ["packet.md"])


class AnswersClosedPipe:
    """Stands in for stdout after the reader has gone."""
    def __init__(self, fd, error):
        self.fd, self.error = fd, error

    def write(self, text):
        raise self.error

    def flush(self):
        raise self.error

    def fileno(self):
        return self.fd


class APipeClosedOnWindowsIsAQuietExit(unittest.TestCase):
    def run_as_script(self, error):
        with tempfile.TemporaryDirectory() as tmp:
            fd = os.open(os.path.join(tmp, "pipe.txt"), os.O_WRONLY | os.O_CREAT)
            try:
                # no arguments: the usage text is printed, which is the write that fails
                with mock.patch.object(sys, "argv", [str(ANSWERS_BRIDGE)]), mock.patch.object(sys, "stdout", AnswersClosedPipe(fd, error)):
                    runpy.run_path(str(ANSWERS_BRIDGE), run_name="__main__")
            finally:
                os.close(fd)

    def test_errno_22_from_a_closed_pipe_is_a_traceback(self):
        for number in (errno.EINVAL, errno.EPIPE):
            with self.subTest(errno=number):
                try:
                    with self.assertRaises(SystemExit) as done:
                        self.run_as_script(OSError(number, "Invalid argument"))
                except OSError as exc:      # the fault: it came out of the script as a traceback
                    self.fail(f"the closed pipe came out as {type(exc).__name__}: {exc}")
                self.assertEqual(done.exception.code, 0)

    def test_another_write_error_is_still_shown(self):
        with self.assertRaises(OSError) as raised:
            self.run_as_script(OSError(errno.ENOSPC, "No space left on device"))
        self.assertEqual(raised.exception.errno, errno.ENOSPC)

    @unittest.skipUnless(os.name == "nt", "a closed pipe raises errno 22 only on Windows")
    def test_a_real_closed_pipe_on_windows_is_a_traceback(self):
        # The child waits for a line on stdin, so the pipe is closed before it prints the usage text.
        wait = "import sys, runpy; sys.stdin.readline(); sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name='__main__')"
        child = subprocess.Popen([sys.executable, "-I", "-B", "-c", wait, str(ANSWERS_BRIDGE)],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        child.stdout.close()
        try:
            child.stdin.write(b"\n")
            child.stdin.close()
            err = child.stderr.read()
            child.wait(timeout=60)
        finally:
            child.kill()
            child.stderr.close()
        self.assertEqual(err.decode("utf-8", "replace"), "")
        self.assertEqual(child.returncode, 2)       # bad usage, as with the pipe open
