"""keep must exit with CANNOT_START (2), not 1, when check_start meets a mistake every start would repeat."""

try:
    import numpy  # noqa: F401  loaded before any patch of sys.modules: dropped from there, it cannot load twice in one process
except ImportError:
    numpy = None
import unittest

import direct_run

import argparse
import importlib.util
import sys
import types
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"


def load_holder(monkeypatch):
    # check_start needs none of the holder's helper modules before the model check, so stand-ins keep the test off the card.
    for name in ("count", "embed", "index", "meaning_packet", "reservation", "save"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    monkeypatch.setattr(sys, "path", list(sys.path))
    spec = importlib.util.spec_from_file_location("holder_h103", SCRIPTS / "holder.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_h103_check_start_exits_with_cannot_start(tmp_path, monkeypatch, capsys):
    holder = load_holder(monkeypatch)
    a = argparse.Namespace(root=str(tmp_path), index=str(tmp_path), model=str(tmp_path / "missing_dir"), count=None, port=0)
    with pytest.raises(SystemExit) as caught:
        holder.check_start(a)
    assert holder.CANNOT_START == 2
    assert caught.value.code == holder.CANNOT_START
    err = capsys.readouterr().err
    assert "keep: the holder cannot start:" in err
    assert "the model folder does not exist" in err


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
