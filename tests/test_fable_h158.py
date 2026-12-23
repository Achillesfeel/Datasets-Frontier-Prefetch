import unittest

import direct_run

from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import prefetch


def test_h158_only_real_rate_limit_replies_are_retried(monkeypatch):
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


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
