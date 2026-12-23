"""A failed `lane.py open` leaves no holder behind, and the lane says what really happened. Offline, with stand-ins.

The stand-in holder.py has the real one's two levels: `keep` runs `start` as its child. `start` writes its process
id to `pid`, then adds a byte to `beat` ten times a second until the file `quit` appears. The tests ask the system
whether that process is there: a holder starved of the processor for a second is still a running holder.
"""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts"
sys.path.insert(0, str(SCRIPTS))
import lane  # noqa: E402

HOLDER = '''
import json, os, subprocess, sys, time
from pathlib import Path
here, index = Path(__file__).parent, Path(sys.argv[3])
mode = (here / "mode").read_text()
if sys.argv[1] == "keep":
    cmd = [sys.executable, "-u", __file__, "start", *sys.argv[2:]]
    if mode == "keeper dies":
        subprocess.Popen(cmd)
        while not (here / "beat").exists():
            time.sleep(0.05)
        sys.exit(9)
    sys.exit(subprocess.run(cmd).returncode)
(here / "pid").write_text(str(os.getpid()))         # before the first beat: where `beat` is, this is whole
end = time.monotonic() + 60
while time.monotonic() < end and not (here / "quit").exists():
    with open(here / "beat", "a") as f:
        f.write(".")
    time.sleep(0.1)
'''


def ended(pid, wait):
    """True when that process has gone, at once or within `wait` seconds. Asked of the system, not of lane.py."""
    if os.name == "nt":
        import ctypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.restype = ctypes.c_void_p               # a handle is a pointer: an int would cut it short
        k.WaitForSingleObject.argtypes, k.CloseHandle.argtypes = [ctypes.c_void_p, ctypes.c_uint32], [ctypes.c_void_p]
        handle = k.OpenProcess(0x00100000, False, pid)        # SYNCHRONIZE: enough to wait, not to end it
        if not handle:
            if ctypes.get_last_error() != 87:                 # ERROR_INVALID_PARAMETER: no process has this id
                raise ctypes.WinError(ctypes.get_last_error())
            return True
        try:
            return k.WaitForSingleObject(handle, int(wait * 1000)) == 0
        finally:
            k.CloseHandle(handle)
    end = time.monotonic() + wait
    while True:
        try:
            os.kill(pid, 0)                                   # signal 0 sends nothing, it only asks
        except ProcessLookupError:
            return True
        except OSError:
            pass
        if time.monotonic() >= end:
            return False
        time.sleep(0.02)


class FailedOpen(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(scratch.cleanup)
        base = Path(scratch.name)
        self.root, self.lane, self.here = base / "root", base / "lane", base / "scripts"
        self.root.mkdir()
        shutil.copytree(SCRIPTS, self.here, ignore=shutil.ignore_patterns("__pycache__"))
        (self.root / "a.py").write_text("x = 1\n", encoding="utf-8")
        (self.here / "index.py").write_text("", encoding="utf-8")
        (self.here / "holder.py").write_text(HOLDER, encoding="utf-8")
        self.beat, self.note = self.here / "beat", self.lane / "index" / "LIVE.json"
        self.addCleanup(self.end_stand_in)

    def end_stand_in(self):
        (self.here / "quit").touch()
        self.running(10)                                      # it looks for `quit` ten times a second

    def running(self, wait=0):
        """Whether the stand-in holder is still there after `wait` seconds; it returns as soon as it has gone."""
        if not self.beat.exists():
            return False
        return not ended(int((self.here / "pid").read_text()), wait)

    def last_moment(self):
        """The clock of a holder that goes live just as the wait runs out: its notice appears with the very reading
        that says the time is up, so no earlier look can have seen it. Never at the first reading, which sets the end."""
        self.readings += 1
        if self.readings == 1 or not self.beat.exists():
            return time.monotonic()
        self.note.parent.mkdir(exist_ok=True)
        self.note.write_text(json.dumps({"pid": int((self.here / "pid").read_text())}), encoding="utf-8")
        return time.monotonic() + 10_000

    def clock(self):
        """The wait runs out as soon as the holder is known to run, however slow the machine is."""
        return time.monotonic() + (10_000 if self.beat.exists() else 0)

    def open(self, mode="never live", sleep=time.sleep, clock=None):
        (self.here / "mode").write_text(mode)
        shim = types.SimpleNamespace(monotonic=clock or self.clock, sleep=sleep, strftime=time.strftime, perf_counter=time.perf_counter)
        with patch.object(lane, "HERE", self.here), patch.object(lane, "time", shim), \
                patch.object(lane, "missing", return_value=([], "model")):
            return self.run_lane("open", self.root, self.lane)

    def run_lane(self, *argv):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = lane.main([str(a) for a in argv])
        return code, json.loads(out.getvalue())

    def assert_stopped(self):
        self.assertTrue(self.beat.exists(), "the stand-in holder never ran")
        self.assertFalse(self.running(2), "the holder is still running after open returned")

    def test_a_timeout_stops_the_holder_and_the_status_is_true(self):
        code, out = self.open()
        self.assertEqual(code, 0)
        self.assert_stopped()
        self.assertFalse(out["held"])
        _, status = self.run_lane("status", self.lane)
        self.assertFalse(status["held"])
        self.assertFalse(status["live"])
        self.assertIn("the holder was stopped", status["why_not_held"])

    @unittest.skipUnless(os.name == "nt", "a Windows venv puts a launcher process above each Python")
    def test_a_timeout_stops_the_holder_under_a_venv_launcher(self):
        venv = self.here / "venv"
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True, stdin=subprocess.DEVNULL)
        with patch.object(lane.sys, "executable", str(venv / "Scripts" / "python.exe")):
            self.open()
        self.assert_stopped()

    def test_a_dead_keeper_leaves_no_holder(self):
        _, out = self.open("keeper dies", clock=time.monotonic)
        self.assertIn("ended with code 9", out["why_not_held"])
        self.assert_stopped()

    def test_an_interrupted_open_leaves_no_holder(self):
        def sleep(seconds):
            if self.beat.exists() and not interrupted:
                interrupted.append(1)
                raise KeyboardInterrupt
            time.sleep(seconds)
        interrupted = []
        with self.assertRaises(KeyboardInterrupt):
            self.open(sleep=sleep, clock=time.monotonic)
        self.assert_stopped()

    def test_a_holder_live_at_the_last_moment_is_kept(self):
        self.readings = 0
        _, out = self.open(clock=self.last_moment)
        self.assertGreater(self.readings, 1)
        self.assertTrue(out["held"], out["why_not_held"])
        self.assertTrue(self.running())

    def test_a_stopped_holder_leaves_no_notice(self):
        real = lane.stop_tree

        def late(proc):
            self.note.parent.mkdir(exist_ok=True)
            self.note.write_text(json.dumps({"pid": proc.pid}), encoding="utf-8")
            return real(proc)
        with patch.object(lane, "stop_tree", late):
            _, out = self.open()
        self.assertFalse(out["held"])
        self.assertFalse(self.note.exists())

    def test_a_notice_of_another_running_holder_stays(self):
        real = lane.stop_tree

        def other(proc):
            self.note.parent.mkdir(exist_ok=True)
            self.note.write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
            return real(proc)
        with patch.object(lane, "stop_tree", other):
            self.open()
        self.assertTrue(self.note.exists())

    def test_an_unconfirmed_stop_is_not_called_stopped(self):
        with patch.object(lane, "stop_tree", return_value=[4242]):
            _, out = self.open()
        self.assertNotIn("was stopped", out["why_not_held"])
        self.assertIn("4242", out["why_not_held"])


if __name__ == "__main__":
    unittest.main()
