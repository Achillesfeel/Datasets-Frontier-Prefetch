import unittest

import direct_run

from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
from pathlib import Path
import subprocess

script = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts/prefetch.py"
spec = importlib.util.spec_from_file_location("prefetch", script)
batch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(batch)


class Str38(str):
    """A str as Python 3.8 has it: no removeprefix."""

    @property
    def removeprefix(self):
        raise AttributeError("'str' object has no attribute 'removeprefix'")


class Executor38(ThreadPoolExecutor):
    """Python 3.8's shutdown signature: no cancel_futures."""

    def shutdown(self, wait=True):
        super().shutdown(wait=wait)


def test_x194_runs_on_python_38(tmp_path, monkeypatch, capsys):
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


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
