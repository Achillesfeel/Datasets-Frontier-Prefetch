import unittest

import direct_run

import importlib.util
import sys
import types
import unittest.mock
from pathlib import Path

import numpy as np
import pytest

scripts = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts"
sys.path.insert(0, str(scripts))
with unittest.mock.patch.dict(sys.modules, {"embed": types.ModuleType("embed")}):
    spec = importlib.util.spec_from_file_location("index", scripts / "index.py")
    index = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(index)


def test_f156_failed_embed_still_closes_saver(tmp_path, monkeypatch):
    root, out = tmp_path / "tree", tmp_path / "idx"
    root.mkdir()
    out.mkdir()
    for name in ("a.py", "b.py", "c.py"):
        (root / name).write_text("".join(f"{name[0]}_{i} = {i}\n" for i in range(20)), encoding="utf-8")

    class FakeGpu:
        device = "fake"

        def __init__(self, *args, **kw):
            self.seconds, self.chunks, self.calls = {"tokenise": 0.0, "card": 0.0}, 0, 0

        def embed(self, texts):
            self.calls += 1
            if self.calls > 1:
                raise RuntimeError("CUDA out of memory")
            return np.ones((len(texts), 8), dtype=np.float32)

    closes = []
    real_close = index.save.Saver.close

    def close(self):
        closes.append(1)
        return real_close(self)

    monkeypatch.setattr(index.gpu, "Gpu", FakeGpu, raising=False)
    monkeypatch.setattr(index.save.Saver, "close", close)
    monkeypatch.setattr(index, "EMBED_AT", 1)
    a = types.SimpleNamespace(root=str(root), index=str(out), model="m", seconds=0, max_tokens=256,
                              token_budget=4096, readers=2, meter=0)
    with pytest.raises(RuntimeError, match="CUDA"):
        index.build(a)
    assert closes == [1], "saver.close() was skipped after the card failed"
    again = index.save.Saver(out, "m", 256)
    assert len(again.done) == 1 and len(again.known) >= 1


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
