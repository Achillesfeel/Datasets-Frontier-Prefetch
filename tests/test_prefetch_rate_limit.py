"""A spent rate limit: ask gh once when it resets, then wait only when that fits the deadline. Fake gh, no network."""
import contextlib
from email.utils import formatdate
import importlib.util
import io
import itertools
import json
from pathlib import Path
import subprocess
import threading
import time
import unittest
from unittest.mock import patch

script = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts/prefetch.py"
spec = importlib.util.spec_from_file_location("prefetch_rate_limit", script)
batch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(batch)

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


if __name__ == "__main__":
    unittest.main()
