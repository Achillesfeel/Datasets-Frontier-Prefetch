"""A failed `lane.py open` leaves no holder behind, and the lane says what really happened. Offline, with stand-ins.

The stand-in holder.py has the real one's two levels: `keep` runs `start` as its child. `start` adds a byte to
`beat` ten times a second until the file `quit` appears, so a growing file means a holder that is still running.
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
if mode == "live at the last moment":
    index.mkdir(exist_ok=True)
    (index / "LIVE.json").write_text(json.dumps({"pid": os.getpid()}))
end = time.monotonic() + 60
while time.monotonic() < end and not (here / "quit").exists():
    with open(here / "beat", "a") as f:
        f.write(".")
    time.sleep(0.1)
'''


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
        end = time.monotonic() + 10
        while self.running() and time.monotonic() < end:
            pass

    def running(self):
        size = self.beat.stat().st_size if self.beat.exists() else 0
        time.sleep(1)
        return self.beat.exists() and self.beat.stat().st_size > size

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
        self.assertFalse(self.running(), "the holder is still running after open returned")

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
        _, out = self.open("live at the last moment")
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
