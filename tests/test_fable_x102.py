"""X102: folder_packet.py must say which Python it needs instead of dying with a TypeError on an old one."""

import unittest

import direct_run

import ast
from collections import namedtuple
import importlib.util
from pathlib import Path
import sys

import pytest

scripts = Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"
sys.path.insert(0, str(scripts))


def load():
    spec = importlib.util.spec_from_file_location("folder_packet_x102", scripts / "folder_packet.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_x102_old_python_gets_clear_message(monkeypatch):
    assert hasattr(load(), "main")   # loads normally on the real interpreter; also caches its imports
    old = namedtuple("version_info", "major minor micro releaselevel serial")(3, 8, 10, "final", 0)
    monkeypatch.setattr(sys, "version_info", old)   # simulate the stock python3 of Ubuntu 20.04
    with pytest.raises(SystemExit) as caught:
        load()
    message = str(caught.value.code)
    assert "3.10" in message and "folder_packet.py" in message


SAFE_FROM = {("collections", "Counter"), ("pathlib", "Path")}   # in Python 3.8 as well
SAFE = {"argparse", "codecs", "json", "os", "stat", "sys"}


def test_x102_check_runs_before_anything_an_old_python_cannot_run():
    # Faking version_info leaves the rest of the module to the new interpreter, so the order is checked in the source.
    source = (scripts / "folder_packet.py").read_text(encoding="utf-8")
    body = ast.parse(source, feature_version=(3, 8)).body   # a syntax error would come before any check
    check = next(i for i, node in enumerate(body) if isinstance(node, ast.If) and "version_info" in ast.unparse(node.test))
    for node in body[:check]:
        line = ast.unparse(node)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue                                         # the docstring
        if isinstance(node, ast.Import):
            assert {a.name for a in node.names} <= SAFE, f"before the version check: {line}"
        elif isinstance(node, ast.ImportFrom):
            assert {(node.module, a.name) for a in node.names} <= SAFE_FROM, f"before the version check: {line}"
        else:
            raise AssertionError(f"runs before the version check: {line}")


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
