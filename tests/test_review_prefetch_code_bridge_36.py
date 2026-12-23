"""bridge.py: a holder answer of the wrong shape, an --out write that fails half way, and a pipe closed on Windows.

C447 and C449: a 2xx answer that is JSON but not the shape a verb reads (a list, null, a find answer without
its keys) came out as a traceback and exit 1. It is exit 4 with "unexpected answer from the holder".
C448: `ask --out FILE` emptied FILE on open, so a write that failed left the earlier packet gone and half of a
new one in its place.
C450: on Windows a write to a pipe the reader closed raises OSError errno 22, not BrokenPipeError, so the quiet
exit did not run.

All behavioural. No holder is started: `call` is replaced, and the pipe test runs bridge.py with no arguments.
"""
import contextlib
import errno
import io
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"
BRIDGE = SCRIPTS / "bridge.py"
sys.path.insert(0, str(SCRIPTS))

import bridge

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

    def test_reveals_bug_a_list_or_null_answer_is_a_traceback(self):
        for args in self.VERBS:
            for answer in ([], None, "text", 7):
                with self.subTest(verb=args[0], answer=answer):
                    self.refused(answer, *args)

    def test_reveals_bug_a_find_answer_without_its_keys_is_a_traceback(self):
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

    def test_reveals_bug_a_full_disk_leaves_half_a_packet_in_place_of_the_old_one(self):
        code, out = self.ask(OSError(errno.ENOSPC, "No space left on device"))
        self.assertEqual(code, 2, out)
        self.assertIn("cannot write --out", out)
        self.assertEqual(self.out.read_bytes(), OLD)
        self.assertEqual(os.listdir(self.folder), ["packet.md"])      # and nothing half written beside it

    def test_reveals_bug_ctrl_c_during_the_write_leaves_half_a_packet(self):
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


class ClosedPipe:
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
                with mock.patch.object(sys, "argv", [str(BRIDGE)]), mock.patch.object(sys, "stdout", ClosedPipe(fd, error)):
                    runpy.run_path(str(BRIDGE), run_name="__main__")
            finally:
                os.close(fd)

    def test_reveals_bug_errno_22_from_a_closed_pipe_is_a_traceback(self):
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
    def test_reveals_bug_a_real_closed_pipe_on_windows_is_a_traceback(self):
        # The child waits for a line on stdin, so the pipe is closed before it prints the usage text.
        wait = "import sys, runpy; sys.stdin.readline(); sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name='__main__')"
        child = subprocess.Popen([sys.executable, "-I", "-B", "-c", wait, str(BRIDGE)],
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


if __name__ == "__main__":
    unittest.main()
