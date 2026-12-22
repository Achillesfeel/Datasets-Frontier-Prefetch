import unittest

import direct_run

from pathlib import Path
import subprocess
import sys
import types

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import prefetch


def test_h157_recheck_hold_extended_during_sleep(monkeypatch):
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


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
