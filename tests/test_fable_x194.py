import unittest

import direct_run

import ast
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


def test_x194_source_has_nothing_python_38_lacks():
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


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
