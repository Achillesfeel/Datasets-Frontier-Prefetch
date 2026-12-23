try:
    import numpy  # noqa: F401  loaded before any patch of sys.modules: dropped from there, it cannot load twice in one process
except ImportError:
    numpy = None
import unittest

import direct_run

import os
from pathlib import Path
import sys
import types

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import meaning_packet as mp  # noqa: E402


def model(folder):
    (folder / "model.onnx").write_bytes(b"graph")
    (folder / "tokenizer.json").write_bytes(b"{}")
    (folder / "weights.bin").write_bytes(b"aaaa")
    e = object.__new__(mp.Embedder)
    e.pool, e.device, e.batch, e.runtime = "cls", "cpu", 16, "1 1"
    e.folder, e.onnx = folder, folder / "model.onnx"
    return e


def test_replaced_weights_of_same_size_and_time_change_identity(tmp_path):
    e = model(tmp_path)
    weights = tmp_path / "weights.bin"
    stamp = 1_700_000_000_000_000_000
    os.utime(weights, ns=(stamp, stamp))
    before = e.identity()
    weights.write_bytes(b"bbbb")
    os.utime(weights, ns=(stamp, stamp))
    assert e.identity() != before


def test_a_new_time_alone_keeps_identity(tmp_path):
    e = model(tmp_path)
    weights = tmp_path / "weights.bin"
    os.utime(weights, ns=(1_700_000_000_000_000_000,) * 2)
    before = e.identity()
    os.utime(weights, ns=(1_600_000_000_000_000_000,) * 2)
    assert e.identity() == before


def test_new_device_with_same_runtime_version_is_timed(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "onnxruntime", types.SimpleNamespace(__version__="1.0"))
    available, timed = ["cpu"], []
    monkeypatch.setattr(mp, "devices", lambda: list(available))
    monkeypatch.setattr(mp, "choice_files", lambda given: (tmp_path / "choice.json",))

    def time_device(given, device, pool):
        timed.append(device)
        return {"cpu": 10.0, "cuda": 90.0}[device]

    monkeypatch.setattr(mp, "time_device", time_device)
    assert mp.fastest(None, "cls")[0] == "cpu"
    available.append("cuda")
    assert mp.fastest(None, "cls")[0] == "cuda"
    assert timed == ["cpu", "cpu", "cuda"]
    assert mp.fastest(None, "cls")[0] == "cuda"
    assert timed == ["cpu", "cpu", "cuda"]


def test_missing_relative_folder_is_seen_inside_root(tmp_path, monkeypatch):
    root = tmp_path / "project"
    sub = root / "sub"
    sub.mkdir(parents=True)
    monkeypatch.chdir(sub)
    real = Path.resolve

    def old_resolve(self, strict=False):
        # Windows before Python 3.10: a relative path that does not exist comes back unchanged.
        if not self.is_absolute() and not self.exists():
            return self
        return real(self, strict)

    monkeypatch.setattr(Path, "resolve", old_resolve)
    assert mp.inside(Path("new") / "cache", root)
    assert not mp.inside(tmp_path / "elsewhere", root)


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
