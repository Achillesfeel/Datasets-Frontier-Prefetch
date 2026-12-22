import unittest

import direct_run

import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import prefetch


def test_h160_empty_jq_is_no_filter(monkeypatch):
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


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
