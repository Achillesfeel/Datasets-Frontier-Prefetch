"""Faults three reviews reported in lane.py. Each fault has a test that failed before its fix. The rest guard the
fixes, and NotFaults records two reports that proved wrong. Offline, with stand-ins."""
import contextlib
import ctypes
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts"
sys.path.insert(0, str(SCRIPTS))
import lane  # noqa: E402

WINDOWS = os.name == "nt"


def run(*argv):
    with contextlib.redirect_stdout(io.StringIO()) as out:
        code = lane.main([str(a) for a in argv])
    return code, json.loads(out.getvalue())


def sleeper(seconds=60):
    return subprocess.Popen([sys.executable, "-I", "-c", f"import time; time.sleep({seconds})"], stdin=subprocess.DEVNULL)


ENDED = []                                            # kept to the end of the run: see ended_pid


def ended_pid():
    proc = sleeper(0)
    proc.wait()
    ENDED.append(proc)                                # Windows gives an id out again once the last handle on it closes
    return proc.pid


class Base(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(scratch.cleanup)
        self.base = Path(scratch.name)
        self.root, self.lane, self.no_model = self.base / "root", self.base / "lane", self.base / "no model"
        self.root.mkdir()
        self.no_model.mkdir()
        (self.root / "a.py").write_text("x = 1\ny = 2\n", encoding="utf-8")
        self.note, self.page = self.lane / "index" / "LIVE.json", self.lane / "CLOSE.md"

    def open(self):
        return run("open", self.root, self.lane, "--model", self.no_model)

    def held(self, keeper, note=None):
        """An open lane that says a holder with this process id holds it, with this text in LIVE.json."""
        self.assertEqual(self.open()[0], 0)
        self.note.parent.mkdir(exist_ok=True)
        if note is not None:
            self.note.write_text(note if isinstance(note, str) else json.dumps(note), encoding="utf-8")
        info = json.loads((self.lane / "LANE.json").read_text(encoding="utf-8"))
        lane.write_lane(self.lane, info | {"held": True, "holder_pid": keeper})

    def child(self):
        proc = sleeper()
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        return proc

    def state(self):
        return json.loads((self.lane / "LANE.json").read_text(encoding="utf-8"))["state"]

    def findings(self, *rows):
        p = self.base / "findings.tsv"
        p.write_text("\n".join(rows) + "\n", encoding="utf-8")
        return p


class Close(Base):                                    # F183, F181, F182
    def test_a_page_that_cannot_be_written_is_reported(self):
        self.open()
        for page in (self.base / "no such folder" / "CLOSE.md", self.base):
            code, out = run("close", self.lane, "--page", page)
            self.assertEqual(code, lane.EXIT_FAILED)
            self.assertIn("closing page", out["error"])
            self.assertEqual(self.state(), "open")
        self.assertEqual(run("close", self.lane)[0], 0)

    def test_a_foreign_holder_is_refused_before_the_walk_and_the_page(self):
        self.held(ended_pid(), {"root": str(self.base)})
        mine = self.base / "mine.md"
        mine.write_text("mine", encoding="utf-8")
        with patch.object(lane, "walk", side_effect=lane.walk) as walk:
            code, _ = run("close", self.lane, "--page", mine)
        self.assertEqual(code, lane.EXIT_STATE)
        self.assertEqual(mine.read_text(encoding="utf-8"), "mine")
        self.assertEqual(walk.call_count, 0)

    def test_a_damaged_notice_is_reported(self):
        self.held(ended_pid())
        for text in ("", '{"root": ', "[]"):
            with self.subTest(text=text):
                self.note.write_text(text, encoding="utf-8")
                code, out = run("close", self.lane)
                self.assertEqual(code, lane.EXIT_FAILED)
                self.assertIn("LIVE.json", out["error"])
        self.note.write_text('{"root": 5}', encoding="utf-8")
        self.assertEqual(run("close", self.lane)[0], lane.EXIT_STATE)
        self.assertFalse(self.page.exists())

    def test_a_dead_holder_is_reported_at_once_and_its_notice_stays(self):
        self.held(ended_pid(), {"root": str(self.root), "pid": ended_pid(), "port": 9, "token": "t"})
        with patch.object(lane, "ask_holder", return_value=None), patch.object(lane, "STOP_WAIT", 3):
            t = time.monotonic()
            code, out = run("close", self.lane)
        self.assertLess(time.monotonic() - t, 2)
        self.assertEqual(code, lane.EXIT_FAILED)      # as the guide says: the owner removes a stale notice
        self.assertIn("already ended", out["error"])
        self.assertTrue(self.note.exists())
        self.note.unlink()
        self.assertEqual(run("close", self.lane)[0], 0)

    def test_a_silent_holder_that_still_runs_is_not_called_ended(self):
        proc = self.child()
        for keeper, holder in ((proc.pid, ended_pid()), (ended_pid(), proc.pid)):
            with self.subTest(keeper=keeper):
                self.held(keeper, {"root": str(self.root), "pid": holder})
                with patch.object(lane, "ask_holder", return_value=None), patch.object(lane, "STOP_WAIT", 0.2):
                    code, out = run("close", self.lane)
                self.assertEqual(code, lane.EXIT_FAILED)
                self.assertIn("has not stopped yet", out["error"])
                self.note.unlink()
                (self.lane / "LANE.json").unlink()

    @unittest.skipUnless(WINDOWS, "only Windows can wait for another process")
    def test_a_second_close_still_looks_for_the_process(self):
        proc = self.child()
        self.held(proc.pid)
        self.assertEqual(run("close", self.lane)[0], lane.EXIT_FAILED)
        self.assertEqual(self.state(), "open")
        proc.kill()
        proc.wait()
        code, out = run("close", self.lane)
        self.assertEqual((code, out["holder_stopped"]), (0, True))

    @unittest.skipUnless(WINDOWS, "only Windows can wait for another process")
    def test_a_reused_process_id_does_not_keep_the_lane_open(self):      # F180
        proc = self.child()

        def answer(_lane, path, _payload):
            self.note.unlink()
            return {"stopping": True}
        self.held(proc.pid, {"root": str(self.root)})
        os.utime(self.lane / "LANE.json", (time.time() - 3600,) * 2)     # the holder ran an hour ago, the process is new
        with patch.object(lane, "ask_holder", answer):
            code, out = run("close", self.lane)
        self.assertEqual((code, out.get("holder_stopped")), (0, True))

    def test_the_page_stays_short_with_many_long_verdicts(self):
        self.open()
        for i in range(lane.PAGE_LIST + 5):
            p = self.root / f"job{i:03d}" / "VERIFY-REPORT.md"
            p.parent.mkdir()
            p.write_text("PASS " + "z" * 5000 + "\n", encoding="utf-8")
        code, out = run("close", self.lane)
        self.assertEqual(code, 0)
        self.assertEqual(len(out["verdicts"]), lane.PAGE_LIST + 5)       # the output keeps them all, whole
        self.assertEqual(len(out["verdicts"][0]["first_line"]), 5005)
        page = self.page.read_text(encoding="utf-8")
        self.assertEqual(sum(": PASS" in line for line in page.splitlines()), lane.PAGE_LIST)
        self.assertIn("and 5 more (the output of this close", page)
        self.assertLess(max(map(len, page.splitlines())), 400)


class Open(Base):                                     # F172, F170, F166
    def failed_write(self, exc):
        proc = self.child()

        def start(root, folder, *_):
            self.note.parent.mkdir(exist_ok=True)
            self.note.write_text(json.dumps({"pid": proc.pid}), encoding="utf-8")
            return proc, None
        done = types.SimpleNamespace(returncode=0, stdout="", stderr="")
        real = subprocess.run
        with patch.object(lane, "missing", return_value=([], "model")), patch.object(lane, "start_holder", start), \
                patch.object(lane, "write_lane", side_effect=exc), \
                patch.object(lane.subprocess, "run", lambda cmd, **k: done if "index.py" in cmd[2] else real(cmd, **k)), \
                patch.object(lane, "stop_tree", side_effect=lambda p: (p.kill(), p.wait(), [])[2]):
            try:
                return proc, self.open()
            except BaseException as raised:
                return proc, raised

    def test_a_lane_that_cannot_be_recorded_leaves_no_holder(self):
        proc, result = self.failed_write(OSError("disk full"))
        self.assertIsNotNone(proc.poll(), "the holder still runs")
        self.assertFalse(self.note.exists())
        self.assertEqual(result[0], lane.EXIT_FAILED)
        self.assertIn("disk full", result[1]["error"])

    def test_an_interrupt_while_recording_leaves_no_holder(self):
        proc, result = self.failed_write(KeyboardInterrupt())
        self.assertIsNotNone(proc.poll(), "the holder still runs")
        self.assertIsInstance(result, KeyboardInterrupt)

    @unittest.skipUnless(WINDOWS, "elsewhere a reader does not block a replace")
    def test_a_reader_of_lane_json_delays_the_write_only(self):
        self.open()
        fh = open(self.lane / "LANE.json", encoding="utf-8")
        threading.Timer(0.3, fh.close).start()
        lane.write_lane(self.lane, {"root": str(self.root), "state": "closed"})
        self.assertEqual(self.state(), "closed")

    def test_a_second_open_during_the_first_is_refused(self):
        real, second = subprocess.run, []

        def during(cmd, **k):
            if not second:
                second.append(None)
                second[0] = self.open()
            return real(cmd, **k)
        with patch.object(lane.subprocess, "run", during):
            self.assertEqual(self.open()[0], 0)
        self.assertEqual(second[0][0], lane.EXIT_STATE)
        self.assertEqual(run("close", self.lane)[0], 0)
        self.assertEqual(self.open()[0], 0)           # the lock file left behind stops nothing

    def test_a_damaged_lane_json_is_reported(self):
        self.lane.mkdir()
        f = self.findings("a.py\t1\tx = 1")
        for body in (b"", b'{"root": ', b"[]", b"{}", b"\xff\xfe\x00"):
            (self.lane / "LANE.json").write_bytes(body)
            for argv in (["open", self.root, self.lane], ["changed", self.lane], ["check", self.lane, f],
                         ["status", self.lane], ["close", self.lane]):
                with self.subTest(body=body, command=argv[0]):
                    code, out = run(*argv)
                    self.assertEqual(code, lane.EXIT_NO_LANE)
                    self.assertIn("LANE.json", out["error"])
            self.assertEqual((self.lane / "LANE.json").read_bytes(), body)

    def test_a_lane_json_saved_by_notepad_is_read(self):
        self.open()
        p = self.lane / "LANE.json"
        p.write_bytes(b"\xef\xbb\xbf" + p.read_bytes())
        self.assertEqual(run("changed", self.lane)[0], 0)


class Check(Base):                                    # F174 to F178, F167
    def setUp(self):
        super().setUp()
        self.open()

    def test_a_file_named_with_a_hash_is_checked(self):
        (self.root / "#todo.md").write_text("some words\n", encoding="utf-8")
        f = self.findings("# path\tline\tquote", "# a.py\t1\tnot a row", "#note", "a.py\t1\tx = 1", "#todo.md\t1\tother words")
        code, out = run("check", self.lane, f)
        self.assertEqual((code, out["findings"], out["confirmed"]), (lane.EXIT_NOT_CONFIRMED, 2, 1))
        self.assertEqual(run("compare", f, self.findings_b("a.py\t1\tx = 1"))[0], lane.EXIT_DIFFER)
        self.assertEqual(run("compare", out["out"], out["out"])[1]["counts"]["agree"], 2)

    def findings_b(self, *rows):
        p = self.base / "b.tsv"
        p.write_text("\n".join(rows) + "\n", encoding="utf-8")
        return p

    def test_a_link_to_a_secret_is_refused(self):
        (self.root / ".env").write_text("API_KEY=abc\n", encoding="utf-8")
        try:
            os.symlink(self.root / ".env", self.root / "notes.txt")
        except OSError:
            self.skipTest("this login may not make links")
        out = lane.confirm_on_disk(self.root, "notes.txt", 1, "API_KEY=abc")
        self.assertFalse(out["confirmed"])
        self.assertIn("secret", out["note"])

    @unittest.skipUnless(WINDOWS, "a junction is a Windows link")
    def test_a_junction_to_a_secret_folder_is_refused(self):
        import _winapi
        (self.root / ".ssh").mkdir()
        (self.root / ".ssh" / "config").write_text("KEY abc\n", encoding="utf-8")
        _winapi.CreateJunction(str(self.root / ".ssh"), str(self.root / "notes"))
        out = lane.confirm_on_disk(self.root, "notes/config", 1, "KEY abc")
        self.assertFalse(out["confirmed"])
        self.assertIn("secret", out["note"])

    @unittest.skipUnless(WINDOWS, "only Windows drops a trailing dot")
    def test_a_trailing_dot_does_not_hide_a_secret(self):
        (self.root / "server.pem").write_text("KEY abc\n", encoding="utf-8")
        (self.root / ".ssh").mkdir()
        (self.root / ".ssh" / "config").write_text("KEY abc\n", encoding="utf-8")
        for rel in ("server.pem.", "server.pem ", ".ssh./config"):
            out = lane.confirm_on_disk(self.root, rel, 1, "KEY abc")
            self.assertFalse(out["confirmed"], rel)

    def test_two_checks_in_one_second_keep_two_files(self):
        f = self.findings("a.py\t1\tx = 1")
        with patch.object(lane.time, "strftime", return_value="20260101-000000"):
            first, second = run("check", self.lane, f)[1]["out"], run("check", self.lane, f)[1]["out"]
        self.assertNotEqual(first, second)
        self.assertEqual(Path(first).name, "check-20260101-000000.tsv")
        self.assertEqual(Path(first).read_bytes(), Path(second).read_bytes())

    def test_an_output_file_that_cannot_be_written_keeps_the_results(self):
        code, out = run("check", self.lane, self.findings("a.py\t1\tx = 1"), "--out", self.base / "none" / "c.tsv")
        self.assertEqual(code, lane.EXIT_FAILED)
        self.assertEqual(out["results"][0]["verdict"], "CONFIRMED")

    def test_a_damaged_notice_falls_back_to_disk(self):
        self.note.parent.mkdir()
        for text in ("", "[]", "{}", '{"port": "x y", "token": "t"}'):
            with self.subTest(text=text):
                self.note.write_text(text, encoding="utf-8")
                code, out = run("check", self.lane, self.findings("a.py\t1\tx = 1"))
                self.assertEqual((code, out["results"][0]["how"]), (0, "disk"))
                self.assertEqual(run("status", self.lane)[1]["live"], False)

    def test_each_file_is_read_once(self):
        (self.root / "b.py").write_text("".join(f"line {n} here\n" for n in range(1, 301)), encoding="utf-8")
        f = self.findings(*(f"b.py\t{n}\tline {n} here" for n in range(300, 0, -3)), "b.py\t10\tline 20 here", "a.py\t2\ty = 2")
        opened, real = [], open

        def counted(p, *a, **k):
            opened.append(Path(p).name)
            return real(p, *a, **k)
        with patch.object(lane, "open", counted, create=True):
            code, out = run("check", self.lane, f)
        self.assertEqual(code, lane.EXIT_NOT_CONFIRMED)
        self.assertEqual([r["verdict"] for r in out["results"]], ["CONFIRMED"] * 100 + ["NOT CONFIRMED", "CONFIRMED"])
        self.assertEqual((opened.count("b.py"), opened.count("a.py")), (1, 1))

    def test_the_holder_is_asked_several_at_once_and_the_order_stays(self):
        self.note.parent.mkdir()
        self.note.write_text("{}", encoding="utf-8")
        turn, first_in, second_in, first_out = threading.Lock(), threading.Event(), threading.Event(), threading.Event()
        calls, waits = [], []

        def answer(_lane, _path, body):
            with turn:
                calls.append(body["line"])
                mine = len(calls)
            # The first two calls swap stdout as the bridge's own redirects do, and leave in the order they came.
            # That order leaves stdout on the first one's buffer: only the tool's outer redirect puts it back.
            if mine == 1:
                with contextlib.redirect_stdout(io.StringIO()):
                    first_in.set()
                    waits.append(second_in.wait(10))  # passes only when two calls overlap
                first_out.set()
            elif mine == 2:
                waits.append(first_in.wait(10))
                with contextlib.redirect_stdout(io.StringIO()):
                    second_in.set()
                    waits.append(first_out.wait(10))
            return {"confirmed": body["line"] % 2 == 0, "found": True, "on_that_exact_line": False, "note": str(body["line"])}
        with patch.object(lane, "ask_holder", answer), contextlib.redirect_stdout(io.StringIO()) as mine:
            lane.main(["check", str(self.lane), str(self.findings(*(f"a.py\t{n}\tq" for n in range(1, 41))))])
            left = sys.stdout                         # read here: leaving this redirect would put stdout back whatever the tool did
        self.assertEqual(waits, [True, True, True])
        self.assertIs(left, mine)
        self.assertEqual([r["note"] for r in json.loads(mine.getvalue())["results"]], [str(n) for n in range(1, 41)])


class FakeKernel:
    """keep (10) has a child (20) that ends before it can be opened. Later Windows gives 20 to a stranger, whose child
    is 30. Process 40 is a true child of 20, started while 20 ran. A handle here is the process id."""
    def __init__(self, now):
        self.born = {10: now - 1000, 40: now - 500, 30: now + 600_000_000}
        self.rows, self.i, self.ended = [(20, 10), (30, 20), (40, 20)], 0, []

    def CreateToolhelp32Snapshot(self, *_):
        return 99

    def Process32FirstW(self, _, ref):
        self.i = 0
        return self.Process32NextW(_, ref)

    def Process32NextW(self, _, ref):
        if self.i == len(self.rows):
            return 0
        ref._obj.pid, ref._obj.parent = self.rows[self.i]
        self.i += 1
        return 1

    def OpenProcess(self, _access, _inherit, pid):
        if pid in self.born:
            return pid
        ctypes.set_last_error(87)
        return None

    def TerminateProcess(self, handle, _):
        self.ended.append(handle)

    def WaitForSingleObject(self, handle, _):
        return 0 if handle in self.ended else 258

    def CloseHandle(self, _):
        return 1


@unittest.skipUnless(WINDOWS, "the Windows way to end a process tree")
class StopTree(unittest.TestCase):                    # F169
    def test_a_stranger_with_a_reused_parent_id_is_left_alone(self):
        class Record(ctypes.Structure):
            _fields_ = [("size", ctypes.c_ulong), ("pid", ctypes.c_ulong), ("parent", ctypes.c_ulong)]
        k = FakeKernel(time.time_ns() // 100 + 116_444_736_000_000_000)

        def times(handle, first, *_):
            first._obj.dwHighDateTime, first._obj.dwLowDateTime = k.born[handle] >> 32, k.born[handle] & 0xFFFFFFFF
            return 1
        k.GetProcessTimes = times
        with patch.object(lane, "windows_kernel", return_value=(k, Record)):
            left = lane.stop_tree_windows(types.SimpleNamespace(pid=10))
        self.assertEqual((sorted(set(k.ended)), left), ([10, 40], []))


class NotFaults(Base):                                # F168, F179: the walk leaves out every name with a line break
    def test_a_name_with_a_line_break_reaches_neither_list_nor_page(self):
        try:
            (self.root / "notes\u2028v2.txt").write_text("x", encoding="utf-8")
        except OSError:
            self.skipTest("this drive does not take the name")
        self.open()
        self.assertEqual(run("changed", self.lane)[1]["counts"], {"added": 0, "changed": 0, "deleted": 0})
        self.assertEqual(list(lane.walk(self.root)), ["a.py"])


if __name__ == "__main__":
    unittest.main()
