"""Review items C568-C571 for prefetch.py: each test fails on the code before its fix. All behavioural."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

script = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts/prefetch.py"
spec = importlib.util.spec_from_file_location("prefetch_review_48", script)
batch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(batch)


def cp(cmd, rc, out=b"", err=b""):
    return subprocess.CompletedProcess(cmd, rc, out, err)


class ReviewTests(unittest.TestCase):
    def test_c568_reveals_bug_primary_holds_without_deadline_wait_past_the_retry_cap(self):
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
             patch.object(batch.subprocess, "run", lambda cmd, **k: cp(cmd, 0, b"1")):
            row = batch.read_one("gh", "user", None, limits=limits)
        self.assertLessEqual(sum(slept), batch.MAX_RETRY_WAIT, slept)
        self.assertFalse(row["ok"])
        self.assertIn("The core limit is spent.", row["error"])

    def test_c569_reveals_bug_huge_retry_after_raises_out_of_read_one(self):
        for digits in (400, 5000):  # 400: float overflow in Limits.pause; 5000: int() refuses on Python 3.11+
            with self.subTest(digits=digits):
                error = b"HTTP 429: rate limit exceeded. Retry-After: " + b"9" * digits
                calls = []

                def reply(cmd, **k):
                    calls.append(cmd)
                    return cp(cmd, 1, b"", error)

                with patch.object(batch.time, "sleep", lambda s: None), \
                     patch.object(batch.subprocess, "run", reply):
                    row = batch.read_one("gh", "user", None)
                self.assertEqual((row["ok"], row["exit"], len(calls)), (False, 1, 1))
                self.assertIn("HTTP 429", row["error"])

    def test_c570_reveals_bug_list_line_is_cut_at_a_separator_other_than_lf(self):
        for mark in ("\x0c", "\x85", "\u2028", "\u2029", "\x1c", "\x1d", "\x1e"):
            with self.subTest(mark=repr(mark)):
                jq = f'.name + "a{mark}b"'
                text = f"repos/a/b\t{jq}\r\nuser\n"
                self.assertEqual(batch.list_entries(text), [("repos/a/b", jq), ("user", None)])

    def test_c571_reveals_bug_non_finite_number_loses_every_row(self):
        def reply(cmd, **k):
            return cp(cmd, 0, b'{"n": 1e999}' if cmd[-1] == "repos/a/b" else b'{"login": "x"}')

        out, err = io.StringIO(), io.StringIO()
        with patch.object(batch, "find_gh", return_value="gh"), patch.object(batch.subprocess, "run", reply), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = batch.main(["repos/a/b", "user", "--jobs", "1"])
        rows = json.loads(out.getvalue())
        self.assertEqual(code, 1)
        self.assertEqual((rows[0]["path"], rows[0]["ok"], rows[0]["data"]), ("repos/a/b", False, None))
        self.assertIn("NaN or Infinity", rows[0]["error"])
        self.assertEqual((rows[1]["ok"], rows[1]["data"]), (True, {"login": "x"}))


if __name__ == "__main__":
    unittest.main()
