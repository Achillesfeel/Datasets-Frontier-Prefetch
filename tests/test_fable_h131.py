try:
    import numpy  # noqa: F401  loaded before any patch of sys.modules: dropped from there, it cannot load twice in one process
except ImportError:
    numpy = None
import unittest

import direct_run

import json
from pathlib import Path
import sys
import types

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import meaning_packet as mp


def test_h131_failing_dml0_does_not_hide_dml1(tmp_path, monkeypatch):
    # dml:0 exists but cannot run the model; dml:1 is the real card; dml:2 and dml:3 do not exist.
    monkeypatch.setitem(sys.modules, "onnxruntime", types.SimpleNamespace(__version__="0.0-test"))
    monkeypatch.setattr(mp, "devices", lambda: ["cpu", "dml:0", "dml:1", "dml:2", "dml:3"])
    answers = {"cpu": 10.0, "dml:0": None, "dml:1": 95.0, "dml:2": None, "dml:3": None}
    timed = []

    def fake_time(given, device, pool):
        timed.append(device)
        return answers[device]

    monkeypatch.setattr(mp, "time_device", fake_time)
    best, speeds = mp.fastest(str(tmp_path), "cls", fresh=True)
    assert "dml:1" in timed, "dml:1 was never timed after dml:0 failed"
    assert best == "dml:1"
    assert speeds == {"cpu": 10.0, "dml:1": 95.0}
    saved = json.loads((tmp_path / mp.CHOICE_FILE).read_text(encoding="utf-8"))
    assert saved["fastest"] == "dml:1"


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
