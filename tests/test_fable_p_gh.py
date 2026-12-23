"""Regression tests for the prefetch.py review findings F213, F214 and F217 to F221. Fake gh, no network.
F216 is in test_fable_f216.py; no test is named for F215."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

script = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts/prefetch.py"
spec = importlib.util.spec_from_file_location("prefetch_fable_gh", script)
batch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(batch)

# Runs prefetch.py as a program. gh always reports a secondary limit, so its worker sits in the 60-second wait.
RUNNER = """
import runpy, subprocess, sys
script, log = sys.argv[1:3]
def run(cmd, **kwargs):
    with open(log, "a") as f:
        f.write("call\\n")
    return subprocess.CompletedProcess(cmd, 1, b"", b"gh: You have exceeded a secondary rate limit. (HTTP 403)")
subprocess.run = run
sys.argv = [script, "user"]
runpy.run_path(script, run_name="__main__")
"""
# Starts RUNNER, sends it a real Ctrl-C once it has called gh, and prints the seconds it took to stop.
# On Windows this has a console of its own, so the Ctrl-C reaches nothing else.
INTERRUPTER = """
import os, signal, subprocess, sys, time
if os.name == "nt":
    import ctypes
    ctypes.windll.kernel32.SetConsoleCtrlHandler(None, False)
child = subprocess.Popen([sys.executable, "-c", *sys.argv[1:]], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
end = time.monotonic() + 30
while not os.path.exists(sys.argv[-1]) and time.monotonic() < end:
    time.sleep(0.05)
time.sleep(1)
if os.name == "nt":
    ctypes.windll.kernel32.SetConsoleCtrlHandler(None, True)
    ctypes.windll.kernel32.GenerateConsoleCtrlEvent(0, 0)
else:
    child.send_signal(signal.SIGINT)
start = time.monotonic()
try:
    child.wait(timeout=15)
    print(time.monotonic() - start, child.returncode)
except subprocess.TimeoutExpired:
    child.kill()
    print("still running")
"""


def cli(args, reply, sleep=lambda seconds: None):
    out, err = io.StringIO(), io.StringIO()
    with patch.object(batch, "find_gh", return_value="gh"), patch.object(batch.subprocess, "run", side_effect=reply), \
            patch.object(batch, "run_capped", lambda cmd, timeout, cap: (batch.subprocess.run(cmd, timeout=timeout), False)), \
            patch("time.sleep", sleep), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = batch.main(args)
        except SystemExit as exc:
            return exc.code, None, err.getvalue()
    return code, json.loads(out.getvalue()), err.getvalue()


def ok(cmd, **kwargs):
    return subprocess.CompletedProcess(cmd, 0, b'{"ok":1}', b"")


class FableGhTests(unittest.TestCase):
    def test_f213_colon_placeholders_that_gh_fills_are_refused(self):
        # gh's own pattern is (\:(owner|repo|branch)\b|\{[a-z]+\}), applied anywhere in the endpoint
        for path in ("repos/:owner/:repo/issues", "repos/o/r/branches/:branch", "repos/o/:repo",
                     "search/issues?q=user:owner-name"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "OWNER/REPO"):
                batch.endpoint(path)
        for path in ("search/issues?q=repo:cli/cli", "search/issues?q=user:owners", "search/issues?q=user%3Aowner",
                     "repos/o/r/compare/a:main...b:repository", "repos/owner/repo/branches/branch"):
            with self.subTest(path=path):
                self.assertEqual(batch.endpoint(path), path)

    def test_f214_a_slow_lookup_for_one_limit_does_not_hold_up_the_others(self):
        looking, release, core_read = threading.Event(), threading.Event(), threading.Event()

        def reply(cmd, **kwargs):
            if cmd[-1] == "rate_limit":
                looking.set()
                release.wait(3)
                return subprocess.CompletedProcess(cmd, 1, b"", b"stalled")
            if cmd[-1].startswith("search"):
                return subprocess.CompletedProcess(cmd, 1, b"", b"gh: HTTP 429")
            looking.wait(3)
            if cmd[-1] == "second":
                core_read.set()
            return ok(cmd)
        done = []
        thread = threading.Thread(target=lambda: done.append(
            cli(["--jobs", "2", "search/issues?q=a", "first", "second"], reply)))
        thread.start()
        try:
            self.assertTrue(looking.wait(3))
            self.assertTrue(core_read.wait(1.5), "a core read waited for the search lookup")
        finally:
            release.set()
            thread.join(10)
        self.assertEqual([row["ok"] for row in done[0][1]], [False, True, True])

    def test_f217_a_backoff_that_cannot_finish_returns_the_rate_limit_error(self):
        for error, deadline in ((b"gh: HTTP 429", "1.5"), (b"gh: rate limit (HTTP 429)\nRetry-After: 30", "20")):
            sleeps = []

            def reply(cmd, **kwargs):
                return subprocess.CompletedProcess(cmd, 1, b"", error)
            with self.subTest(error=error):
                # the fake sleep only moves the clock, as a real one would
                clock, real = [0.0], time.monotonic

                def sleep(seconds):
                    sleeps.append(seconds)
                    clock[0] += seconds
                with patch("time.monotonic", lambda: real() + clock[0]):
                    code, rows, _ = cli(["--deadline", deadline, "user"], reply, sleep)
                self.assertEqual((code, rows[0]["exit"], rows[0]["error"]), (1, 1, error.decode()))
                self.assertEqual(sleeps, [])

    def test_f218_jq_text_that_starts_like_html_is_data(self):
        for text in ("<!DOCTYPE html>\n<p>hi</p>", "<html>x</html>"):
            def reply(cmd, **kwargs):
                return subprocess.CompletedProcess(cmd, 0, text.encode() + b"\n", b"")
            with self.subTest(text=text):
                code, rows, _ = cli(["--jq", ".body", "repos/o/r/issues/5"], reply)
                self.assertEqual((code, rows[0]["ok"], rows[0]["data"]), (0, True, text))
                code, rows, _ = cli(["repos/o/r/issues/5"], reply)
                self.assertEqual((code, rows[0]["ok"]), (1, False))
                self.assertIn("HTML page", rows[0]["error"])

    def test_f219_f220_a_huge_deadline_means_no_deadline(self):
        for value in ("inf", "1e12", "5000000"):
            for flags in ([], ["--paginate"]):
                with self.subTest(value=value, flags=flags):
                    limits = []

                    def reply(cmd, **kwargs):
                        limits.append(kwargs["timeout"])
                        threading.Event().wait(0.1)  # so that main has to wait for the row
                        return ok(cmd)
                    code, rows, _ = cli(["--deadline", value, *flags, "user"], reply)
                    self.assertEqual((code, rows[0]["ok"]), (0, True))
                    self.assertLess(limits[0], 2 ** 31 / 1000)  # poll() on Linux takes milliseconds in a C int
        self.assertEqual(cli(["--deadline", "nan", "user"], ok)[0], 2)

    def test_f220_a_filter_that_cannot_be_an_argument_fails_only_its_own_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            reads = Path(tmp, "reads.txt")
            reads.write_bytes(b"user\nlicenses\t.a\x00b\n")
            real = subprocess.run

            def reply(cmd, **kwargs):
                if any("\0" in part for part in cmd):
                    return real([sys.executable, *cmd[1:]], **kwargs)  # raises before it starts anything
                return ok(cmd)
            code, rows, _ = cli(["--list-file", str(reads)], reply)
        self.assertEqual((code, [row["ok"] for row in rows], rows[1]["exit"]), (1, [True, False], 1))
        self.assertIn("null", rows[1]["error"])

    def test_f221_ctrl_c_stops_at_once_and_sends_nothing_more(self):
        with tempfile.TemporaryDirectory() as tmp:
            gh = Path(tmp, "gh.exe" if os.name == "nt" else "gh")
            gh.write_bytes(b"")
            gh.chmod(0o755)
            log = Path(tmp, "log")
            flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
            run = subprocess.run([sys.executable, "-c", INTERRUPTER, RUNNER, str(script), str(log)],
                                 env={**os.environ, "PATH": tmp}, stdin=subprocess.DEVNULL, capture_output=True,
                                 text=True, timeout=60, **flags)
            self.assertNotIn("still running", run.stdout)
            self.assertLess(float(run.stdout.split()[0]), 5, run.stdout + run.stderr)
            self.assertNotEqual(run.stdout.split()[1], "0")
            self.assertEqual(log.read_text(), "call\n")


if __name__ == "__main__":
    unittest.main()
