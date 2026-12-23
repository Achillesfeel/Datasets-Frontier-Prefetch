try:
    import numpy  # noqa: F401  loaded before any patch of sys.modules: dropped from there, it cannot load twice in one process
except ImportError:
    numpy = None
import unittest

import direct_run

import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import embed  # noqa: E402


def test_h076_device_names_pick_the_right_provider(monkeypatch, tmp_path):
    seen = []
    picked = ["cpu"]

    class Tok:
        @classmethod
        def from_file(cls, path):
            return cls()

        def no_padding(self):
            pass

        def enable_truncation(self, n):
            pass

        def token_to_id(self, t):
            return 0

    class Session:
        def __init__(self, path, so, providers=None):
            seen.append(providers)

        def get_providers(self):
            return ["CPUExecutionProvider"]

        def get_inputs(self):
            return []

    monkeypatch.setitem(sys.modules, "onnxruntime", types.SimpleNamespace(
        SessionOptions=types.SimpleNamespace, InferenceSession=Session))
    monkeypatch.setitem(sys.modules, "tokenizers", types.SimpleNamespace(Tokenizer=Tok))
    monkeypatch.setattr(embed, "mp", types.SimpleNamespace(
        model_dir=lambda m: (tmp_path, tmp_path / "model.onnx"), fastest=lambda m, p: (picked[0],)))

    cpu, cuda, dml = "CPUExecutionProvider", "CUDAExecutionProvider", "DmlExecutionProvider"
    good = {"cpu": [cpu], "cuda": [cuda, cpu], "cuda:1": [(cuda, {"device_id": 1}), cpu]}
    for name in ("dml:1", "dml: 1", "dml:+1", "dml:1:label"):
        good[name] = [(dml, {"device_id": 1}), cpu]
    for name, providers in good.items():
        embed.Gpu("m", device=name)
        assert seen[-1] == providers, name
        picked[0] = name
        embed.Gpu("m")
        assert seen[-1] == providers, "auto " + name

    count = len(seen)
    for bad in ("dml", "dml:", "gpu", "gpu:0", "CUDA:1", "xyz:3", "cpu:0"):
        with pytest.raises(ValueError, match="unknown device"):
            embed.Gpu("m", device=bad)
    assert len(seen) == count


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
