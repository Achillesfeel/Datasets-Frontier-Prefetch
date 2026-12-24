"""Tests for prefetch.py. Offline."""
import ast
import concurrent.futures
import contextlib
import io
import itertools
import json
import os
import runpy
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from email.utils import formatdate
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import prefetch
import prefetch as batch


script = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts/prefetch.py"
PAGES = 100


FAKE_GH = (
    "import sys, time\n"
    f"for _ in range({PAGES}):\n"
    "    sys.stdout.write('x' * 1000)\n"
    "    sys.stdout.flush()\n"
    "    with open(sys.argv[1], 'a') as log:\n"
    "        log.write('p')\n"
    "    time.sleep(0.02)\n"
)


def test_paginate_stops_gh_at_max_bytes(tmp_path, monkeypatch):
    log = tmp_path / "pages.log"
    real_popen, started = subprocess.Popen, []

    def fake_popen(command, **kwargs):
        assert "--paginate" in command
        started.append(real_popen([sys.executable, "-c", FAKE_GH, str(log)], **kwargs))
        return started[-1]

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    row = batch.read_one("gh", "repos/org/project/issues", None, max_bytes=2500, paginate=True,
                         deadline_at=time.monotonic() + 60)
    # the fault: gh was left running after the cap, still asking for pages
    assert [proc.poll() is not None for proc in started] == [True], "gh was still running when read_one returned"
    pages = len(log.read_text())
    assert row["ok"] is False and row["exit"] == 1
    assert "exceeds --max-bytes 2500" in row["error"]
    # the fault: gh ran on to the last page after the cap was passed
    assert pages < PAGES // 2, f"gh produced {pages} of {PAGES} pages after the cap was passed"
    assert "at least" in row["error"] and "lower bound" in row["error"]
    assert 2500 < row["bytes"] < PAGES * 1000


def test_hold_measures_time_left_after_lock_wait(monkeypatch):
    clock = [2.1]

    class SlowLock:
        """Stands for a lock held by learn() during a lookup that ends at t=10."""

        def __enter__(self):
            clock[0] = 10.0
            return self

        def __exit__(self, *exc):
            return False

    limits = batch.Limits()
    limits.locks["core"] = SlowLock()
    limits.holds["core"] = (103.0, "GitHub's core rate limit is spent.")
    monkeypatch.setattr(batch, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    delay, secondary, why = limits.hold("core")

    assert secondary is False
    assert why == "GitHub's core rate limit is spent."
    # The hold ends at t=103 and the lock was acquired at t=10, so 93 s remain, not 103 - 2.1 = 100.9.
    assert delay == 93.0


def test_recheck_hold_extended_during_sleep(monkeypatch):
    clock = [1000.0]
    sleeps = []
    calls = []
    limits = prefetch.Limits()

    def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 1:  # another row is refused 19 seconds into this row's wait
            clock[0] += 19
            limits.learn("gh", "core", "You have exceeded a secondary rate limit", None)
            clock[0] += seconds - 19
        else:
            clock[0] += seconds

    def run(cmd, **kwargs):
        calls.append(cmd)
        if len(calls) == 1:
            return subprocess.CompletedProcess(cmd, 1, b"", b"gh: You have exceeded a secondary rate limit (HTTP 403)")
        return subprocess.CompletedProcess(cmd, 0, b"{}", b"")

    monkeypatch.setattr(prefetch, "time", types.SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep))
    monkeypatch.setattr(prefetch.subprocess, "run", run)

    row = prefetch.read_one("gh", "repos/org/project", None, limits=limits)

    # The hold now ends 19 seconds after this row woke, so no second request may be sent inside it.
    assert len(calls) == 1, "a request was sent while the extended secondary hold was still running"
    assert row["ok"] is False
    assert row["exit"] == 1
    assert "secondary rate limit" in row["error"]
    assert "Wait at least 60 seconds" in row["error"]


def test_only_real_rate_limit_replies_are_retried(monkeypatch):
    calls, sleeps, reply = [], [], {}

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        if "--include" in cmd:  # the rate_limit lookup made by Limits.look_up
            raise subprocess.CalledProcessError(1, cmd, b"", b"gh: Not Found (HTTP 404)")
        return subprocess.CompletedProcess(cmd, 1, b"", reply["stderr"].encode())

    monkeypatch.setattr(prefetch.subprocess, "run", fake_run)
    monkeypatch.setattr(prefetch.time, "sleep", sleeps.append)

    def read(stderr, limits, jq=None):
        calls.clear()
        sleeps.clear()
        reply["stderr"] = stderr
        row = prefetch.read_one("gh", "repos/o/r/issues", jq, limits=limits)
        assert (row["ok"], row["exit"], row["error"]) == (False, 1, stderr)
        lookups = sum("--include" in cmd for cmd in calls)
        return len(calls) - lookups, lookups, list(sleeps)

    # Permanent errors that only contain the words: one request, no lookup, no wait.
    shared = prefetch.Limits()
    bad_filter = '.[] | select(.title | test("rate limit")'
    jq_error = f"failed to parse jq expression (line 1, column 41)\n    {bad_filter}\n    ^  unexpected EOF"
    for stderr, jq in [("gh: Rate limiting is not enabled. (HTTP 404)", None),
                       (jq_error, bad_filter), (jq_error, bad_filter), (jq_error, bad_filter)]:
        assert read(stderr, shared, jq) == (1, 0, []), stderr
    assert shared.failed_lookups == 0 and shared.empty_lookups == {}

    # The same batch can still look up a real rate limit, and retries it with the same backoff.
    requests, lookups, waits = read("gh: API rate limit exceeded for user ID 1. (HTTP 403)", shared)
    assert requests == 4 and lookups >= 1 and waits == [2, 4, 8]

    # Both forms of a 429 are still retried, with or without a message.
    for stderr in ("gh: HTTP 429", "gh: Too many requests (HTTP 429)"):
        requests, lookups, waits = read(stderr, prefetch.Limits())
        assert requests == 4 and lookups >= 1 and waits == [2, 4, 8], stderr

    # A 403 that is not about a rate limit is still final.
    assert read("gh: Resource not accessible by integration (HTTP 403)", prefetch.Limits()) == (1, 0, [])


def test_stated_retry_after_is_shared_and_never_cut_short(monkeypatch, capsys):
    clock, calls, sleeps, waits = [1000.0], [], [], []

    def sleep(seconds):
        sleeps.append(seconds)
        clock[0] += seconds

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        wait = waits.pop(0) if len(waits) > 1 else waits[0]
        if wait is None:
            return subprocess.CompletedProcess(cmd, 0, b"{}", b"")
        return subprocess.CompletedProcess(cmd, 1, b"", f"gh: HTTP 429. Retry-After: {wait}".encode())

    monkeypatch.setattr(prefetch, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep))
    monkeypatch.setattr(prefetch.subprocess, "run", fake_run)
    monkeypatch.setattr(prefetch, "find_gh", lambda: "gh")

    # More rows than jobs: only requests already in flight are sent, and nothing is retried early.
    waits[:] = [300]
    paths = [f"repos/org/project{i}" for i in range(20)]
    assert prefetch.main(["--jobs", "4", "--deadline", "600", *paths]) == 1
    rows = json.loads(capsys.readouterr().out)
    assert sleeps == []
    assert 1 <= len(calls) <= 4
    assert sum(row["error"].startswith("Not requested.") for row in rows) == 20 - len(calls)

    def read(replies, deadline, limits=None):
        calls.clear()
        sleeps.clear()
        waits[:] = replies
        row = prefetch.read_one("gh", "user", None, deadline_at=clock[0] + deadline, limits=limits)
        return row["ok"], len(calls), list(sleeps)

    assert read([5, None], 600) == (True, 2, [5])  # fits: waited in full
    assert read([40, 40, None], 600) == (False, 2, [40])  # the second wait is over the 20 seconds left
    assert read([30, None], 20) == (False, 1, [])  # fits the budget, but not the deadline
    assert read([0, None], 600) == (True, 2, [2])  # a stated 0 gets the usual backoff

    # A later secondary refusal with no stated wait does not shorten the hold.
    limits = prefetch.Limits()
    assert read([300], 600, limits) == (False, 1, [])
    limits.learn("gh", "core", "secondary rate limit", None)
    assert limits.hold("core")[0] == 300


def test_empty_jq_is_no_filter(monkeypatch):
    calls = []

    def reply(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, b'{"name": "r"}\n', b"")

    monkeypatch.setattr(prefetch, "find_gh", lambda: "gh")
    monkeypatch.setattr(prefetch.subprocess, "run", reply)
    stream = io.StringIO()
    with contextlib.redirect_stdout(stream):
        code = prefetch.main(["--jq", "", "repos/o/r"])
    rows = json.loads(stream.getvalue())
    assert code == 0
    assert rows[0]["data"] == {"name": "r"}
    assert calls == [["gh", "api", "--method", "GET", "--", "repos/o/r"]]


def test_interrupt_prints_finished_rows(monkeypatch, capsys):
    release = threading.Event()

    def fake_read_one(gh, path, *args):
        if path == "b":
            release.wait(30)  # stands in for a row waiting out a rate-limit hold
        return {"path": path, "ok": True, "exit": 0, "data": 1}

    def fake_as_completed(pending, timeout=None):
        done, _ = concurrent.futures.wait(pending, return_when=concurrent.futures.FIRST_COMPLETED)
        yield from done
        raise KeyboardInterrupt  # Ctrl-C arrives while the last row is still waiting

    monkeypatch.setattr(batch, "find_gh", lambda: "gh")
    monkeypatch.setattr(batch, "read_one", fake_read_one)
    monkeypatch.setattr(batch, "as_completed", fake_as_completed)
    try:
        with pytest.raises(KeyboardInterrupt):
            batch.main(["a", "b"])
    finally:
        release.set()
    out = capsys.readouterr().out
    assert out.strip(), "the finished rows were discarded on interrupt"
    rows = json.loads(out)
    assert rows[0] == {"path": "a", "ok": True, "exit": 0, "data": 1}
    assert rows[1]["path"] == "b"
    assert rows[1]["ok"] is False
    assert rows[1]["data"] is None
    assert rows[1]["error"]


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
    def test_colon_placeholders_that_gh_fills_are_refused(self):
        # gh's own pattern is (\:(owner|repo|branch)\b|\{[a-z]+\}), applied anywhere in the endpoint
        for path in ("repos/:owner/:repo/issues", "repos/o/r/branches/:branch", "repos/o/:repo",
                     "search/issues?q=user:owner-name"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "OWNER/REPO"):
                batch.endpoint(path)
        for path in ("search/issues?q=repo:cli/cli", "search/issues?q=user:owners", "search/issues?q=user%3Aowner",
                     "repos/o/r/compare/a:main...b:repository", "repos/owner/repo/branches/branch"):
            with self.subTest(path=path):
                self.assertEqual(batch.endpoint(path), path)

    def test_a_slow_lookup_for_one_limit_does_not_hold_up_the_others(self):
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

    def test_a_backoff_that_cannot_finish_returns_the_rate_limit_error(self):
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

    def test_jq_text_that_starts_like_html_is_data(self):
        for text in ("<!DOCTYPE html>\n<p>hi</p>", "<html>x</html>"):
            def reply(cmd, **kwargs):
                return subprocess.CompletedProcess(cmd, 0, text.encode() + b"\n", b"")
            with self.subTest(text=text):
                code, rows, _ = cli(["--jq", ".body", "repos/o/r/issues/5"], reply)
                self.assertEqual((code, rows[0]["ok"], rows[0]["data"]), (0, True, text))
                code, rows, _ = cli(["repos/o/r/issues/5"], reply)
                self.assertEqual((code, rows[0]["ok"]), (1, False))
                self.assertIn("HTML page", rows[0]["error"])

    def test_a_huge_deadline_means_no_deadline(self):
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

    def test_a_filter_that_cannot_be_an_argument_fails_only_its_own_row(self):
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

    def test_ctrl_c_stops_at_once_and_sends_nothing_more(self):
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


class Str38(str):
    """A str as Python 3.8 has it: no removeprefix."""

    @property
    def removeprefix(self):
        raise AttributeError("'str' object has no attribute 'removeprefix'")


class Executor38(ThreadPoolExecutor):
    """Python 3.8's shutdown signature: no cancel_futures."""

    def shutdown(self, wait=True):
        super().shutdown(wait=wait)


def test_runs_on_python_38(tmp_path, monkeypatch, capsys):
    try:
        cleaned = batch.endpoint(Str38("/repos/cli/cli"))
    except AttributeError as exc:
        raise AssertionError(f"endpoint() needs Python 3.9: {exc}")
    assert cleaned == "repos/cli/cli"
    assert batch.endpoint(Str38("repos/cli/cli")) == "repos/cli/cli"

    def reply(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, b"{}", b"")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(batch, "find_gh", lambda environ=None: "gh")
    monkeypatch.setattr(batch.subprocess, "run", reply)
    monkeypatch.setattr(batch, "ThreadPoolExecutor", Executor38)
    try:
        code = batch.main(["/repos/cli/cli"])
    except TypeError as exc:
        raise AssertionError(f"main() needs Python 3.9: {exc}")
    rows = json.loads(capsys.readouterr().out)
    assert code == 0
    assert rows == [{"path": "repos/cli/cli", "ok": True, "exit": 0, "data": {}}]


def test_source_has_nothing_python_38_lacks():
    # The stand-ins above see only the calls the happy path makes on their own objects; the source shows the rest.
    tree = ast.parse(script.read_text(encoding="utf-8"), feature_version=(3, 8))
    guarded = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Try) and any("TypeError" in ast.unparse(h.type) for h in node.handlers if h.type):
            guarded.update(id(n) for part in node.body for n in ast.walk(part))
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            assert node.attr not in ("removeprefix", "removesuffix"), f"line {node.lineno}: str.{node.attr} needs Python 3.9"
        if isinstance(node, ast.Call) and any(k.arg == "cancel_futures" for k in node.keywords):
            assert id(node) in guarded, f"line {node.lineno}: cancel_futures needs Python 3.9 and no TypeError is caught"


def test_missing_gh_error_names_the_searched_path(tmp_path, monkeypatch, capsys):
    """gh is installed, but the inherited PATH lacks its folder, as under the Dock, launchd or cron."""
    searched = tmp_path / "searched"
    installed = tmp_path / "installed"
    searched.mkdir()
    installed.mkdir()
    for name in ("gh", "gh.exe"):
        (installed / name).write_text("")
        (installed / name).chmod(0o755)
    assert prefetch.find_gh({"PATH": str(installed)})  # gh is usable once its folder is on PATH

    monkeypatch.setenv("PATH", str(searched))
    with pytest.raises(SystemExit) as stop:
        prefetch.main(["user"])

    captured = capsys.readouterr()
    assert stop.value.code == 2
    assert captured.out == ""
    assert "GitHub CLI (gh) is unavailable in this task" in captured.err
    assert f"PATH={searched}" in captured.err, "the error does not say which PATH was searched"


class ClosedPipe:
    """Stands in for stdout after the reader (for example head -n 1) has closed the pipe on POSIX."""

    def write(self, text):
        raise BrokenPipeError(32, "Broken pipe")

    def flush(self):
        raise BrokenPipeError(32, "Broken pipe")


def test_closed_pipe_stops_quietly(tmp_path, monkeypatch):
    for name in ("gh", "gh.exe"):
        fake = tmp_path / name
        fake.write_bytes(b"")
        fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))

    def reply(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, b"{}", b"")

    def leave(code):
        raise SystemExit(code)

    monkeypatch.setattr(subprocess, "run", reply)
    monkeypatch.setattr(os, "_exit", leave)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "argv", [str(script), "--jsonl", "repos/a/b", "repos/c/d"])
    monkeypatch.setattr(sys, "stdout", ClosedPipe())
    # Before the fix the BrokenPipeError escapes the entry point as a traceback instead of a quiet exit.
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(script), run_name="__main__")
    assert stopped.value.code == 141


class BatchTests(unittest.TestCase):
    def test_first_line_uses_plain_selector_and_preserves_blank_subject(self):
        for raw, expected in [(b"subject\r\n\r\nbody\r\n", "subject"), (b"\nbody\n", ""), (b"single", "single")]:
            def reply(cmd, **kwargs):
                self.assertEqual(cmd[5], ".commit.message")
                return subprocess.CompletedProcess(cmd, 0, raw, b"")
            code, rows = self.cli(["--jq", ".commit.message", "--first-line", "repos/org/project/commits/main"], reply)
            self.assertEqual((code, rows[0]["data"]), (0, expected))

    def cli(self, args, response):
        stream = io.StringIO()
        with patch.object(batch, "find_gh", return_value="gh"), patch.object(batch.subprocess, "run", side_effect=response), contextlib.redirect_stdout(stream):
            result = batch.main(args)
        return result, json.loads(stream.getvalue())

    def test_single_result_preserves_json_types(self):
        for value in [[], [1], [1, 2], {}, {"a": None}, 0, False, None, "text"]:
            with self.subTest(value=value):
                def reply(cmd, **kwargs):
                    self.assertEqual(cmd, ["gh", "api", "--method", "GET", "--", "user"])
                    self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
                    return subprocess.CompletedProcess(cmd, 0, json.dumps(value).encode(), b"")
                result, rows = self.cli(["user"], reply)
                self.assertEqual(result, 0)
                self.assertEqual(rows, [{"path": "user", "ok": True, "exit": 0, "data": value}])

    def test_projected_text_query_commas_duplicate_order_and_overlap(self):
        gate, lock, later = threading.Barrier(3), threading.Lock(), threading.Event()
        vals = ["repos/org/b/issues?labels=a,b", "user", "user"]
        seen = []
        def reply(cmd, **kwargs):
            self.assertEqual(cmd[:6], ["gh", "api", "--method", "GET", "--jq", ".name"])
            self.assertEqual(cmd[-2], "--")
            gate.wait(timeout=3)
            with lock:
                seen.append(cmd[-1])
                both = seen.count("user") == 2
            if cmd[-1] != "user":  # the first input answers last, so completion order is never input order
                self.assertTrue(later.wait(timeout=3))
                time.sleep(0.2)  # lets the two rows before it be collected
            elif both:
                later.set()
            return subprocess.CompletedProcess(cmd, 0, (cmd[-1] + "\n").encode(), b"")
        result, rows = self.cli(["--jq", ".name", "--jobs", "3", *vals], reply)
        self.assertEqual(result, 0)
        self.assertEqual([r["path"] for r in rows], vals)
        self.assertEqual(sorted(seen), sorted(vals))  # the repeated path is read twice
        self.assertEqual([r["data"] for r in rows], vals)

    def test_invalid_path_is_rejected_before_entire_batch(self):
        for item in ["-f", "--method", "https://example.com/demo", "//external/api", "user a", "../user", "graphql", "a\\b", "a#b",
                     "repos/{owner}/{repo}/pulls/12", "repos/o/{repo}", "search/issues?q=repo:{owner}/{repo}"]:
            # gh is "found", so exit 2 can only come from the endpoint check and not from a PC without gh
            with self.subTest(path=item), patch.object(batch, "find_gh", return_value="gh"), patch.object(batch.subprocess, "run") as run, contextlib.redirect_stderr(io.StringIO()) as said, self.assertRaises(SystemExit) as err:
                try:
                    batch.main(["--", "user", item])
                finally:
                    run.assert_not_called()
            self.assertEqual(err.exception.code, 2)
            self.assertRegex(said.getvalue(), r"error: (Supply a relative REST endpoint|Each REST endpoint must be a single path|Write the full OWNER/REPO)")

    def test_list_file_is_literal_and_blank_lines_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = Path(tmp) / "[paths].txt"
            paths.write_text("/user\n\nrate_limit\n", encoding="utf-8-sig")
            result, rows = self.cli(["--list-file", str(paths)], lambda cmd, **_: subprocess.CompletedProcess(cmd, 0, b"{}", b""))
        self.assertEqual(result, 0)
        self.assertEqual([r["path"] for r in rows], ["user", "rate_limit"])

    def test_partial_failure_continues_and_is_visible_at_process_exit(self):
        def reply(cmd, **kwargs):
            if cmd[-1] == "missing":
                return subprocess.CompletedProcess(cmd, 1, b'{"message":"missing"}', b"HTTP 404")
            return subprocess.CompletedProcess(cmd, 0, b'[{"id":1}]', b"")
        result, rows = self.cli(["missing", "user"], reply)
        self.assertEqual(result, 1)
        self.assertFalse(rows[0]["ok"])
        self.assertIn("404", rows[0]["error"])
        self.assertEqual(rows[1]["data"], [{"id": 1}])

    def test_invalid_json_timeout_and_launch_error_are_per_request(self):
        def reply(cmd, **kwargs):
            if cmd[-1] == "slow":
                raise subprocess.TimeoutExpired(cmd, 90)
            if cmd[-1] == "absent":
                raise FileNotFoundError("unavailable")
            return subprocess.CompletedProcess(cmd, 0, b"<html>", b"")
        result, rows = self.cli(["slow", "absent", "invalid"], reply)
        self.assertEqual(result, 1)
        self.assertEqual([r["exit"] for r in rows], [124, 1, 1])

    def test_cli_lookup_ignores_current_and_relative_folders(self):
        name = "gh.exe" if batch.os.name == "nt" else "gh"
        with tempfile.TemporaryDirectory() as here, tempfile.TemporaryDirectory() as real:
            planted, wanted = Path(here) / name, Path(real) / name
            for p in (planted, wanted):
                p.write_bytes(b"")
                p.chmod(0o755)
            old = Path.cwd()
            batch.os.chdir(here)
            try:
                sep = batch.os.pathsep
                self.assertIsNone(batch.find_gh({"PATH": ""}), "found a gh.exe in the current folder")
                self.assertIsNone(batch.find_gh({"PATH": "." + sep + "relative"}), "followed a relative PATH entry")
                self.assertEqual(batch.find_gh({"PATH": "." + sep + f'"{real}"'}), str(wanted))
            finally:
                batch.os.chdir(old)

    def test_list_file_trims_whitespace_only_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = Path(tmp) / "paths.txt"
            paths.write_text("user  \n   \n\trate_limit\n", encoding="utf-8")
            result, rows = self.cli(["--list-file", str(paths)], lambda cmd, **_: subprocess.CompletedProcess(cmd, 0, b"{}", b""))
        self.assertEqual((result, [r["path"] for r in rows]), (0, ["user", "rate_limit"]))

    def test_offline_missing_cli_empty_list_and_width(self):
        # Only the first case has no gh: in the others exit 2 must come from the usage check itself.
        for args, gh, cause in [(["user"], None, "GitHub CLI (gh) is unavailable"), ([], "gh", "Name at least one REST endpoint"),
                                (["--jobs", "0", "user"], "gh", "argument --jobs: invalid choice"),
                                (["--jobs", "17", "user"], "gh", "argument --jobs: invalid choice")]:
            with self.subTest(args=args), patch.object(batch, "find_gh", return_value=gh), patch.object(batch.subprocess, "run") as run, contextlib.redirect_stderr(io.StringIO()) as said, self.assertRaises(SystemExit) as err:
                try:
                    batch.main(args)
                finally:
                    run.assert_not_called()
            self.assertEqual(err.exception.code, 2)
            self.assertIn(cause, said.getvalue())


def cli_fixes(b, args, reply):
    out, err = io.StringIO(), io.StringIO()
    with patch.object(b, "find_gh", return_value="gh"), patch.object(b.subprocess, "run", side_effect=reply), \
         patch.object(b, "run_capped", lambda cmd, timeout, cap: (b.subprocess.run(cmd, timeout=timeout), False)), \
         patch("time.sleep", lambda s: None), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try: code = b.main(args)
        except SystemExit as e: code = e.code
    return code, out.getvalue(), err.getvalue()


def rows(text):
    text = text.strip()
    try: return json.loads(text)
    except ValueError: return [json.loads(l) for l in text.splitlines() if l.strip()]


def cp(cmd, rc, out=b"", err=b""): return subprocess.CompletedProcess(cmd, rc, out, err)


class FixTests(unittest.TestCase):
    def test_rate_limit_is_retried_and_404_is_not(self):
        n = {"c": 0}
        def r(cmd, **k):
            n["c"] += 1
            return cp(cmd, 1, b"", b"HTTP 429: API rate limit exceeded") if n["c"] < 3 else cp(cmd, 0, b'{"ok":1}')
        code, out, _ = cli_fixes(batch, ["user"], r)
        self.assertEqual((code, rows(out)[0]["data"], n["c"]), (0, {"ok": 1}, 3))
        m = {"c": 0}
        def r2(cmd, **k):
            m["c"] += 1
            return cp(cmd, 1, b"", b"HTTP 404: Not Found")
        code2, _, _ = cli_fixes(batch, ["user"], r2)
        self.assertEqual((code2, m["c"]), (1, 1))

    def test_endpoints_encoded_or_graphql_in_any_case_are_refused(self):
        for v in ("repos/a/b/%2e%2e/c", "g%72aphql", "repos/a/%252e%252e/x", "GraphQL", "GRAPHQL/", "graphql?x=1", "/Graphql"):
            with self.subTest(endpoint=v), self.assertRaises(ValueError):
                batch.endpoint(v)
        for v in ("repos/a/b/issues?labels=a%2Cb", "repos/a/graphql-tools"):
            with self.subTest(endpoint=v):
                self.assertEqual(batch.endpoint(v), v)

    def test_signal_exit_code(self):
        code, out, _ = cli_fixes(batch, ["user"], lambda cmd, **k: cp(cmd, -9, b"", b""))
        r = rows(out)[0]
        self.assertEqual((r["exit"], r["ok"]), (137, False))
        self.assertTrue("9" in str(r.get("error", "")) or "KILL" in str(r.get("error", "")).upper())

    def test_intermixed_arguments(self):
        code, out, _ = cli_fixes(batch, ["user", "--jobs", "2", "repos/a/b"], lambda cmd, **k: cp(cmd, 0, b"1"))
        self.assertEqual((code, [x["path"] for x in rows(out)]), (0, ["user", "repos/a/b"]))

    def test_utf16_list_file_and_undecodable_list_file(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d, "l.txt")
            f.write_bytes("user\r\nrepos/a/b\r\n".encode("utf-16"))
            code, out, err = cli_fixes(batch, ["--list-file", str(f)], lambda cmd, **k: cp(cmd, 0, b"1"))
            self.assertEqual((code, len(rows(out))), (0, 2))
            g = Path(d, "g.txt")
            g.write_bytes(b"\xff\xfe\x00\xd8\x00")  # utf-16 BOM + lone surrogate
            code2, _, err2 = cli_fixes(batch, ["--list-file", str(g)], lambda cmd, **k: cp(cmd, 0, b"1"))
            self.assertEqual(code2, 2)
            self.assertIn("g.txt", err2)

    def test_invalid_utf8_output_stays_ok(self):
        code, out, _ = cli_fixes(batch, ["--jq", ".name", "user"], lambda cmd, **k: cp(cmd, 0, b"caf\xff\n"))
        self.assertEqual((code, rows(out)[0]["ok"]), (0, True))
        code2, out2, _ = cli_fixes(batch, ["user"], lambda cmd, **k: cp(cmd, 0, b'{"n":"caf\xff"}'))
        self.assertEqual((code2, rows(out2)[0]["ok"]), (0, True))
        self.assertTrue(rows(out2)[0]["data"]["n"].startswith("caf"))

    def test_max_bytes_cap(self):
        big = json.dumps({"x": "a" * 100}).encode()
        code, out, _ = cli_fixes(batch, ["--max-bytes", "10", "user"], lambda cmd, **k: cp(cmd, 0, big))
        r = rows(out)[0]
        self.assertEqual((code, r["ok"], r.get("bytes"), r["data"]), (1, False, len(big), None))
        huge = json.dumps({"x": "a" * 2_000_000}).encode()
        self.assertEqual(cli_fixes(batch, ["user"], lambda cmd, **k: cp(cmd, 0, huge))[0], 1)
        self.assertEqual(cli_fixes(batch, ["--max-bytes", "0", "user"], lambda cmd, **k: cp(cmd, 0, huge))[0], 0)

    def test_empty_and_html_output(self):
        code, out, _ = cli_fixes(batch, ["user"], lambda cmd, **k: cp(cmd, 0, b""))
        r = rows(out)[0]
        self.assertEqual((r["ok"], r["data"]), (True, None))
        # Without --jq: gh applies --jq to JSON only, so a proxy page can never come back as filtered output.
        code2, out2, _ = cli_fixes(batch, ["user"], lambda cmd, **k: cp(cmd, 0, b"<!DOCTYPE html><html><body>proxy</body></html>"))
        self.assertEqual((code2, rows(out2)[0]["ok"]), (1, False))
        code3, out3, _ = cli_fixes(batch, ["user"], lambda cmd, **k: cp(cmd, 0, b"  <html>x</html>"))
        self.assertEqual((code3, rows(out3)[0]["ok"]), (1, False))

    def test_deadline_cuts_a_hung_call(self):
        done = threading.Event()
        def r(cmd, **k):
            if cmd[-1] == "slow":
                done.wait(5)  # hangs until main has returned; a main that waits for it gets an ok row, not 124
            return cp(cmd, 0, b"1")
        out, err = io.StringIO(), io.StringIO()
        with patch.object(batch, "find_gh", return_value="gh"), patch.object(batch.subprocess, "run", side_effect=r), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                batch.main(["--deadline", "1", "fast", "slow"])
            except SystemExit:
                pass
            finally:
                done.set()  # no worker is left waiting
        byp = {x["path"]: x for x in rows(out.getvalue())}
        self.assertEqual(byp["slow"]["exit"], 124)
        self.assertTrue(byp["fast"]["ok"])

    def test_jsonl_is_one_line_per_row_with_index(self):
        _, out2, _ = cli_fixes(batch, ["--jsonl", "a", "b"], lambda cmd, **k: cp(cmd, 0, b"1"))
        lines = [json.loads(line) for line in out2.strip().splitlines()]
        self.assertEqual(sorted(x.get("index") for x in lines), [0, 1])

    def test_paginate_is_passed_to_gh(self):
        seen = []
        def r(cmd, **k):
            seen.append(cmd)
            return cp(cmd, 0, b"[1]")
        code, _, _ = cli_fixes(batch, ["--paginate", "repos/a/b/issues"], r)
        self.assertEqual(code, 0)
        self.assertIn("--paginate", seen[0])

    def test_paginated_object_pages_are_a_list_whatever_the_page_count(self):
        def data(body, *flags):
            code, out, _ = cli_fixes(batch, [*flags, "repos/a/b/actions/runs"], lambda cmd, **k: cp(cmd, 0, body))
            self.assertEqual(code, 0)
            return rows(out)[0]["data"]
        one, two = {"total_count": 2, "workflow_runs": [1]}, {"total_count": 2, "workflow_runs": [2]}
        first, second = json.dumps(one).encode(), json.dumps(two).encode()
        self.assertEqual(data(first + second, "--paginate"), [one, two])
        self.assertEqual(data(first, "--paginate"), [one])
        self.assertEqual(data(first), one)  # without --paginate the reply is unchanged
        self.assertEqual(data(b"[1]", "--paginate"), [1])  # array pages still merge
        self.assertEqual(data(b"[]", "--paginate"), [])

    def test_default_deadline_ends_before_a_120_second_tool_timeout(self):
        seen = []
        def r(cmd, **k):
            seen.append(k["timeout"])
            return cp(cmd, 0, b"1")
        with patch.object(batch, "CALL_TIMEOUT", 1000):
            code, _, _ = cli_fixes(batch, ["user"], r)
        self.assertEqual(code, 0)
        self.assertLess(seen[0], 120)

    def test_paginated_call_is_bound_by_the_deadline_not_the_per_call_cap(self):
        def r(cmd, **k):  # a paginated read that needs 100 seconds
            if k["timeout"] < 100:
                raise subprocess.TimeoutExpired(cmd, k["timeout"])
            return cp(cmd, 0, b"[1]\n[2]")
        code, out, _ = cli_fixes(batch, ["--paginate", "--deadline", "200", "repos/a/b/issues"], r)
        self.assertEqual((code, rows(out)[0]["data"]), (0, [1, 2]))
        code, out, _ = cli_fixes(batch, ["--paginate", "--deadline", "50", "repos/a/b/issues"], r)
        self.assertEqual((code, rows(out)[0]["exit"], rows(out)[0]["error"]), (1, 124, batch.DEADLINE_ERROR))
        code, out, _ = cli_fixes(batch, ["--deadline", "200", "repos/a/b/issues"], r)
        self.assertIn("90 seconds", rows(out)[0]["error"])


class LaunchFixTests(unittest.TestCase):
    """Found by the skill-creator live test before launch."""

    def test_list_file_can_give_each_endpoint_its_own_filter(self):
        d = tempfile.mkdtemp(); f = Path(d, "l.txt")
        f.write_text("repos/a/b/commits/x\t.commit.message\nrepos/a/b/pulls/1\t.state\nrepos/a/b\n", encoding="utf-8")
        seen = {}
        def r(cmd, **k):
            seen[cmd[-1]] = cmd[cmd.index("--jq") + 1] if "--jq" in cmd else None
            return cp(cmd, 0, b'"v"\n' if "--jq" in cmd else b'{"x":1}')
        code, out, err = cli_fixes(batch, ["--list-file", str(f)], r)
        self.assertEqual(code, 0, err)
        self.assertEqual(seen, {"repos/a/b/commits/x": ".commit.message", "repos/a/b/pulls/1": ".state", "repos/a/b": None})
        self.assertEqual(rows(out)[2]["data"], {"x": 1})

    def test_command_line_jq_is_the_default_for_list_lines_without_one(self):
        d = tempfile.mkdtemp(); f = Path(d, "l.txt"); f.write_text("a\nb\t.y\n", encoding="utf-8")
        seen = {}
        def r(cmd, **k):
            seen[cmd[-1]] = cmd[cmd.index("--jq") + 1]
            return cp(cmd, 0, b"v\n")
        code, out, err = cli_fixes(batch, ["--jq", ".x", "--list-file", str(f)], r)
        self.assertEqual((code, seen), (0, {"a": ".x", "b": ".y"}))

    def test_empty_filter_output_is_flagged(self):
        code, out, _ = cli_fixes(batch, ["--jq", ".commit.message", "repos/a/b/pulls/1"], lambda cmd, **k: cp(cmd, 0, b"\n"))
        r = rows(out)[0]
        self.assertTrue(r["ok"])
        self.assertIn("filter may not fit", r.get("note", ""))

    def test_first_line_with_paginate_is_refused(self):
        code, out, err = cli_fixes(batch, ["--jq", ".title", "--first-line", "--paginate", "repos/a/b/issues"],
                             lambda cmd, **k: cp(cmd, 0, b"t\n"))
        self.assertEqual(code, 2)
        self.assertIn("--first-line cannot be combined with --paginate", err)  # the usage line names every option

    def test_first_line_needs_a_filter_for_every_endpoint(self):
        d = tempfile.mkdtemp(); f = Path(d, "l.txt"); f.write_text("a\t.x\nb\n", encoding="utf-8")
        code, out, err = cli_fixes(batch, ["--first-line", "--list-file", str(f)], lambda cmd, **k: cp(cmd, 0, b"v\n"))
        self.assertEqual(code, 2)
        self.assertIn("every endpoint", err)


PRIMARY = b"gh: API rate limit exceeded for user ID 1. (HTTP 403)"
SECONDARY = b"gh: You have exceeded a secondary rate limit. Please wait a few minutes before you try again. (HTTP 403)"


class FakeGh:
    """Fails the first `failures` reads with `error`; answers rate_limit from `spent` ({resource: seconds to reset})."""

    def __init__(self, error=PRIMARY, failures=10**9, spent=None, lookup=True, skew=0):
        self.error, self.failures, self.lookup, self.skew = error, failures, lookup, skew
        self.now = int(time.time()) + skew  # GitHub's clock, ahead of ours by skew seconds
        self.resets = {k: self.now + s for k, s in (spent or {}).items()}
        self.reads, self.lookups, self.sleeps = [], 0, []
        self.lock = threading.Lock()

    def run(self, cmd, **kwargs):
        with self.lock:
            if cmd[-1] == "rate_limit":
                self.lookups += 1
                if not self.lookup:
                    return subprocess.CompletedProcess(cmd, 1, b"", b"gh: Not Found (HTTP 404)")
                body = {"resources": {k: {"limit": 60, "remaining": 0 if k in self.resets else 9,
                                          "reset": self.resets.get(k, self.now + 3000)}
                                      for k in ("core", "search", "code_search")}}
                head = f"HTTP/2.0 200 OK\r\nDate: {formatdate(self.now, usegmt=True)}\r\nX-Note: {{}}\r\n\r\n"
                return subprocess.CompletedProcess(cmd, 0, (head + json.dumps(body)).encode(), b"")
            self.reads.append(cmd[-1])
            if len(self.reads) <= self.failures:
                return subprocess.CompletedProcess(cmd, 1, b"", self.error)
            return subprocess.CompletedProcess(cmd, 0, b'{"ok":1}', b"")

    def reset_text(self, resource):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.resets[resource]))

    def cli(self, *args):
        out = io.StringIO()
        with patch.object(batch, "find_gh", return_value="gh"), patch.object(batch.subprocess, "run", self.run), \
                patch("time.sleep", self.sleeps.append), contextlib.redirect_stdout(out):
            code = batch.main(list(args))
        return code, json.loads(out.getvalue())


def stopped_clock():
    """Sleeps are faked, so with the clock held still a wait is an exact number and a stalled PC cannot change it."""
    return patch("time.monotonic", lambda: 1000.0)


class RateLimitTests(unittest.TestCase):
    def test_reset_past_the_deadline_stops_at_once_and_names_the_time(self):
        gh = FakeGh(spent={"core": 2400})
        code, rows = gh.cli("user")
        self.assertEqual((gh.sleeps, len(gh.reads), gh.lookups), ([], 1, 1))
        self.assertEqual((code, rows[0]["ok"], rows[0]["exit"], rows[0]["data"]), (1, False, 1, None))
        self.assertIn("API rate limit exceeded for user ID 1", rows[0]["error"])
        self.assertIn(gh.reset_text("core"), rows[0]["error"])

    def test_a_big_batch_does_not_keep_calling(self):
        gh = FakeGh(spent={"core": 2400})
        code, rows = gh.cli("--jobs", "8", *[f"repos/a/b/pulls/{i}" for i in range(100)])
        self.assertEqual((code, len(rows), gh.sleeps, gh.lookups), (1, 100, [], 1))
        self.assertLessEqual(len(gh.reads), 8)
        for row in rows:
            self.assertEqual((row["ok"], row["exit"]), (False, 1))
            self.assertIn(gh.reset_text("core"), row["error"])
        self.assertEqual(sum("Not requested" in row["error"] for row in rows), 100 - len(gh.reads))

    def test_reset_inside_the_deadline_is_waited_for_once(self):
        gh = FakeGh(failures=1, spent={"core": 30})
        with stopped_clock():
            code, rows = gh.cli("user")
        self.assertEqual((code, rows[0]["data"], len(gh.reads)), (0, {"ok": 1}, 2))
        self.assertEqual(gh.sleeps, [31])  # the 30 seconds and one more, as both times are whole seconds

    def test_a_longer_deadline_allows_a_wait_over_a_minute(self):
        gh = FakeGh(failures=1, spent={"core": 300})
        with stopped_clock():
            self.assertEqual(gh.cli("--deadline", "600", "user")[0], 0)
        self.assertEqual(gh.sleeps, [301])

    def test_the_wait_uses_githubs_clock(self):
        for skew in (-3600, 3600):
            gh = FakeGh(failures=1, spent={"core": 30}, skew=skew)
            with stopped_clock():
                self.assertEqual(gh.cli("user")[0], 0)
            self.assertEqual(gh.sleeps, [31])

    def test_a_spent_search_limit_does_not_stop_other_reads(self):
        gh = FakeGh(failures=1, spent={"search": 2400})
        code, rows = gh.cli("--jobs", "1", "search/issues?q=a", "search/issues?q=b", "search/code?q=c", "user")
        self.assertEqual([r["ok"] for r in rows], [False, False, True, True])
        self.assertEqual(gh.reads, ["search/issues?q=a", "search/code?q=c", "user"])
        self.assertIn("search rate limit", rows[1]["error"])

    def test_the_free_rate_limit_endpoint_is_still_read(self):
        code, rows = FakeGh(spent={"core": 2400}).cli("--jobs", "1", "--jq", ".x", "user", "rate_limit")
        self.assertEqual([r["ok"] for r in rows], [False, True])

    def test_a_row_that_was_called_never_says_not_requested(self):
        limits, gh = batch.Limits(), FakeGh(b"gh: API rate limit exceeded (HTTP 429)\nRetry-After: 7")
        def sleep(seconds):  # another worker learns the reset while this row waits
            limits.holds["core"] = (time.monotonic() + 2400, "Resets later.")
        with patch.object(batch.subprocess, "run", gh.run), patch("time.sleep", sleep):
            row = batch.read_one("gh", "user", None, deadline_at=time.monotonic() + 100, limits=limits)
        self.assertEqual(row["error"], gh.error.decode() + " Resets later.")

    def test_unknown_reset_keeps_the_short_backoff(self):
        for gh in (FakeGh(lookup=False), FakeGh(spent={})):
            code, rows = gh.cli("user")
            self.assertEqual((code, gh.sleeps, len(gh.reads)), (1, [2, 4, 8], 4))
            self.assertEqual(rows[0]["error"], PRIMARY.decode())

    def test_failed_lookups_are_not_repeated_for_every_row(self):
        gh = FakeGh(lookup=False)
        gh.cli(*[f"repos/a/b/pulls/{i}" for i in range(20)])
        self.assertLessEqual(gh.lookups, 3)

    def test_lookups_that_show_nothing_spent_are_not_repeated_for_every_row(self):
        gh, clock = FakeGh(b"gh: HTTP 429", spent={}), itertools.count(1000)
        with patch("time.monotonic", lambda: next(clock) / 1000):  # no two events share a clock tick, as with a real gh
            code, rows = gh.cli(*[f"repos/a/b/pulls/{i}" for i in range(50)])
        self.assertEqual((code, len(gh.reads), sorted(gh.sleeps)), (1, 200, [2] * 50 + [4] * 50 + [8] * 50))
        self.assertEqual({row["error"] for row in rows}, {"gh: HTTP 429"})
        self.assertLessEqual(gh.lookups, batch.MAX_FAILED_LOOKUPS)

    def test_lookups_that_show_nothing_spent_for_one_limit_leave_the_others_their_own(self):
        limits, gh = batch.Limits(), FakeGh(spent={})
        with patch.object(batch.subprocess, "run", gh.run):
            for _ in range(5):
                limits.looked_at = float("-inf")
                limits.learn("gh", "search", "HTTP 429", None)
            self.assertEqual((gh.lookups, limits.hold("core")), (batch.MAX_FAILED_LOOKUPS, None))
            gh.resets["core"] = gh.now + 2400
            limits.looked_at = float("-inf")
            limits.learn("gh", "core", "HTTP 429", None)
        self.assertIsNotNone(limits.hold("core"))

    def test_secondary_limit_waits_a_minute_once_without_a_lookup(self):
        gh = FakeGh(SECONDARY, failures=1)
        with stopped_clock():
            self.assertEqual(gh.cli("user")[0], 0)
        self.assertEqual((len(gh.reads), gh.lookups, gh.sleeps), (2, 0, [60]))
        gh = FakeGh(SECONDARY)
        code, rows = gh.cli("user")
        self.assertEqual((code, len(gh.reads), len(gh.sleeps)), (1, 2, 1))

    def test_secondary_limit_stops_at_once_when_a_minute_does_not_fit(self):
        gh = FakeGh(SECONDARY)
        code, rows = gh.cli("--deadline", "50", "--jobs", "2", *[f"repos/a/b/pulls/{i}" for i in range(20)])
        self.assertEqual((code, gh.sleeps), (1, []))
        self.assertLessEqual(len(gh.reads), 2)
        self.assertIn("at least 60 seconds", rows[-1]["error"])

    def test_stated_retry_after_and_5xx_are_unchanged(self):
        gh = FakeGh(b"gh: API rate limit exceeded (HTTP 429)\nRetry-After: 7", failures=1, spent={"core": 2400})
        self.assertEqual(gh.cli("user")[0], 0)
        self.assertEqual((gh.sleeps, gh.lookups), ([7], 0))
        gh = FakeGh(b"gh: Bad Gateway (HTTP 502)")
        code, rows = gh.cli("user")
        self.assertEqual((code, len(gh.reads), gh.sleeps, gh.lookups), (1, 1, [], 0))
        self.assertEqual(rows[0]["error"], "gh: Bad Gateway (HTTP 502)")


DEPTH = 100000
DEEP = b"[" * DEPTH + b"]" * DEPTH
HEADERS = b"HTTP/2.0 200 OK\r\nDate: Wed, 01 Jan 2025 00:00:00 GMT\r\n\r\n"
SERVER_NOW = 1735689600


def test_percent_encoded_braces_are_accepted():
    path = "repos/o/r/contents/%7B%7Bcookiecutter.project_slug%7D%7D/setup.py"
    assert prefetch.endpoint(path) == path


@pytest.mark.parametrize("path", ["repos/{owner}/{repo}/pulls", "repos/:owner/:repo/pulls"])
def test_raw_placeholders_are_refused_and_the_message_names_encoded_braces(path):
    with pytest.raises(ValueError) as caught:
        prefetch.endpoint(path)
    assert "%3A" in str(caught.value)
    assert "%7B" in str(caught.value) and "%7D" in str(caught.value)


@pytest.mark.parametrize("seconds, waits", [(109, False), (200, True)])
def test_reset_wait_must_leave_room_for_the_retry(monkeypatch, seconds, waits):
    clock = [1000.0]
    sleeps = []
    calls = []

    def sleep(delay):
        sleeps.append(delay)
        clock[0] += delay

    def run(command, **kwargs):
        if command[-1] == "rate_limit":
            limits = {"resources": {"core": {"remaining": 0, "reset": SERVER_NOW + 107}}}
            return subprocess.CompletedProcess(command, 0, HEADERS + json.dumps(limits).encode(), b"")
        calls.append(command)
        if len(calls) == 1:
            return subprocess.CompletedProcess(command, 1, b"", b"gh: API rate limit exceeded (HTTP 403)")
        return subprocess.CompletedProcess(command, 0, b"{}", b"")

    monkeypatch.setattr(prefetch, "time", SimpleNamespace(
        monotonic=lambda: clock[0], sleep=sleep, time=lambda: SERVER_NOW,
        strftime=time.strftime, gmtime=time.gmtime))
    monkeypatch.setattr(prefetch.subprocess, "run", run)
    row = prefetch.read_one("gh", "repos/o/r", None, deadline_at=clock[0] + seconds)
    if waits:
        assert row["ok"] is True
        assert sleeps == [108]
    else:
        assert sleeps == []
        assert row["exit"] == 1
        assert "HTTP 403" in row["error"] and "resets at 2025-01-01T00:01:47Z" in row["error"]


@pytest.mark.parametrize("paginate", [False, True])
def test_deeply_nested_reply_is_an_error_row(monkeypatch, paginate):
    monkeypatch.setattr(prefetch.subprocess, "run",
                        lambda command, **kwargs: subprocess.CompletedProcess(command, 0, DEEP, b""))
    row = prefetch.read_one("gh", "repos/o/r", None, paginate=paginate)
    assert row["ok"] is False and row["exit"] == 1 and row["data"] is None
    assert "nested too deeply" in row["error"]


def test_deeply_nested_rate_limit_reply_is_a_failed_lookup(monkeypatch):
    monkeypatch.setattr(prefetch.subprocess, "run",
                        lambda command, **kwargs: subprocess.CompletedProcess(command, 0, HEADERS + DEEP, b""))
    limits = prefetch.Limits()
    limits.learn("gh", "core", "API rate limit exceeded (HTTP 403)", None)
    assert limits.failed_lookups == 1
    assert limits.hold("core") is None


def run_batch(monkeypatch, capsys, bad, jsonl):
    def read_one(gh, path, *rest):
        if path == "repos/o/bad":
            return bad(path)
        return {"path": path, "ok": True, "exit": 0, "data": {"n": 1}}

    monkeypatch.setattr(prefetch, "find_gh", lambda: "gh")
    monkeypatch.setattr(prefetch, "read_one", read_one)
    code = prefetch.main(["repos/o/bad", "repos/o/good"] + (["--jsonl"] if jsonl else []))
    out = capsys.readouterr().out
    if jsonl:
        rows = sorted((json.loads(line) for line in out.splitlines()), key=lambda row: row["index"])
        assert [row["index"] for row in rows] == [0, 1]
    else:
        rows = json.loads(out)
    assert code == 1
    assert [row["path"] for row in rows] == ["repos/o/bad", "repos/o/good"]
    assert rows[1]["ok"] is True and rows[1]["data"] == {"n": 1}
    assert rows[0]["ok"] is False and rows[0]["exit"] == 1 and rows[0]["data"] is None
    return rows[0]


@pytest.mark.parametrize("jsonl", [False, True])
def test_worker_exception_keeps_the_other_rows(monkeypatch, capsys, jsonl):
    def bad(path):
        raise RuntimeError("worker broke")

    row = run_batch(monkeypatch, capsys, bad, jsonl)
    assert row["error"] == "RuntimeError: worker broke"


@pytest.mark.parametrize("jsonl", [False, True])
def test_row_too_deep_to_print_keeps_the_other_rows(monkeypatch, capsys, jsonl):
    def bad(path):
        data = []
        for _ in range(DEPTH):
            data = [data]
        return {"path": path, "ok": True, "exit": 0, "data": data}

    row = run_batch(monkeypatch, capsys, bad, jsonl)
    assert "nested too deeply" in row["error"]


def cp_retry(cmd, rc, out=b"", err=b""):
    return subprocess.CompletedProcess(cmd, rc, out, err)


class ReviewTests(unittest.TestCase):
    def test_primary_holds_without_deadline_wait_past_the_retry_cap(self):
        clock = {"now": 1000.0}
        slept = []
        limits = batch.Limits()
        limits.holds["core"] = (clock["now"] + 50, "The core limit is spent.")

        def sleep(seconds):
            slept.append(seconds)
            clock["now"] += seconds
            if len(slept) < 5:  # another worker's refusal moves the hold, as the loop expects
                limits.holds["core"] = (clock["now"] + 50, "The core limit is spent.")

        with patch.object(batch.time, "monotonic", lambda: clock["now"]), \
             patch.object(batch.time, "sleep", sleep), \
             patch.object(batch.subprocess, "run", lambda cmd, **k: cp_retry(cmd, 0, b"1")):
            row = batch.read_one("gh", "user", None, limits=limits)
        self.assertLessEqual(sum(slept), batch.MAX_RETRY_WAIT, slept)
        self.assertFalse(row["ok"])
        self.assertIn("The core limit is spent.", row["error"])

    def test_huge_retry_after_raises_out_of_read_one(self):
        for digits in (400, 5000):  # 400: float overflow in Limits.pause; 5000: int() refuses on Python 3.11+
            with self.subTest(digits=digits):
                error = b"HTTP 429: rate limit exceeded. Retry-After: " + b"9" * digits
                calls = []

                def reply(cmd, **k):
                    calls.append(cmd)
                    return cp_retry(cmd, 1, b"", error)

                with patch.object(batch.time, "sleep", lambda s: None), \
                     patch.object(batch.subprocess, "run", reply):
                    row = batch.read_one("gh", "user", None)
                self.assertEqual((row["ok"], row["exit"], len(calls)), (False, 1, 1))
                self.assertIn("HTTP 429", row["error"])

    def test_list_line_is_cut_at_a_separator_other_than_lf(self):
        for mark in ("\x0c", "\x85", "\u2028", "\u2029", "\x1c", "\x1d", "\x1e"):
            with self.subTest(mark=repr(mark)):
                jq = f'.name + "a{mark}b"'
                text = f"repos/a/b\t{jq}\r\nuser\n"
                self.assertEqual(batch.list_entries(text), [("repos/a/b", jq), ("user", None)])

    def test_non_finite_number_loses_every_row(self):
        def reply(cmd, **k):
            return cp_retry(cmd, 0, b'{"n": 1e999}' if cmd[-1] == "repos/a/b" else b'{"login": "x"}')

        out, err = io.StringIO(), io.StringIO()
        with patch.object(batch, "find_gh", return_value="gh"), patch.object(batch.subprocess, "run", reply), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = batch.main(["repos/a/b", "user", "--jobs", "1"])
        rows = json.loads(out.getvalue())
        self.assertEqual(code, 1)
        self.assertEqual((rows[0]["path"], rows[0]["ok"], rows[0]["data"]), ("repos/a/b", False, None))
        self.assertIn("NaN or Infinity", rows[0]["error"])
        self.assertEqual((rows[1]["ok"], rows[1]["data"]), (True, {"login": "x"}))
