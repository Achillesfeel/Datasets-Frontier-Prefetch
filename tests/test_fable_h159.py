import unittest

import direct_run

import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import prefetch  # noqa: E402


def test_h159_stated_retry_after_is_shared_and_never_cut_short(monkeypatch, capsys):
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


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
