import unittest

import direct_run

import os
from pathlib import Path
import sys
import time
import types

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import lane


def test_x155_reused_pid_counts_as_ended(tmp_path, monkeypatch):
    seen = tmp_path / "LIVE.json"
    seen.write_text("{}", encoding="utf-8")
    hour_ago = time.time() - 3600
    os.utime(seen, (hour_ago, hour_ago))          # the holder wrote its notice an hour ago, then died
    age = {"etime": "00:05"}
    calls = []

    def fake_kill(pid, sig):
        raise PermissionError(1, "Operation not permitted")      # the id now belongs to another user's daemon

    def fake_run(cmd, *args, **kw):
        calls.append(cmd)
        return types.SimpleNamespace(stdout=f"   {age['etime']}\n", stderr="", returncode=0)

    with monkeypatch.context() as m:              # act as Linux or macOS only for these calls
        m.setattr(lane.os, "name", "posix")
        m.setattr(lane.os, "kill", fake_kill, raising=False)
        m.setattr(lane.subprocess, "run", fake_run)
        young = lane.has_ended(4242, seen)        # started 5 s ago: after the notice, so only a reused id
        age["etime"] = "2-03:04:05"
        old = lane.has_ended(4242, seen)          # started two days ago: before the notice, may be the holder
        age["etime"] = ""
        unknown = lane.has_ended(4242, seen)      # ps names no such process: not known, so not ended

    assert young is True, "a process younger than LIVE.json only has the holder's old id"
    assert old is False
    assert unknown is False
    assert calls and calls[0][0] == "ps" and "4242" in calls[0]


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
