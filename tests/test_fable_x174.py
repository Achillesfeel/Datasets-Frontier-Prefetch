import unittest

import direct_run

import importlib.util
from pathlib import Path
import sys

scripts = Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"
sys.path.insert(0, str(scripts))
spec = importlib.util.spec_from_file_location("meaning_packet", scripts / "meaning_packet.py")
mp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mp)


def test_x174_probe_advice_fits_posix(tmp_path, monkeypatch):
    # Parts are missing whatever this machine has installed, so probe() gives its install advice.
    monkeypatch.setattr(mp, "missing_parts", lambda given=None: ["onnxruntime"])
    folder = str(tmp_path / "model")

    monkeypatch.setattr(mp.sys, "platform", "win32")
    windows = mp.probe(folder, "cls", "keywords only")
    monkeypatch.setattr(mp.sys, "platform", "linux")
    linux = mp.probe(folder, "cls", "keywords only")
    monkeypatch.setattr(mp.sys, "platform", "darwin")
    mac = mp.probe(folder, "cls", "keywords only")
    monkeypatch.undo()

    # Windows keeps its advice and every system keeps the same fields.
    assert "onnxruntime-directml" in windows["to_enable_meaning"]
    assert windows["method"] == linux["method"] == mac["method"] == "keywords"
    for out in (linux, mac):
        advice = out["to_enable_meaning"]
        # onnxruntime-directml has no Linux or macOS wheel, so it must not be offered there.
        assert "onnxruntime-directml" not in advice
        # The plain package, which runs on the processor, must be named.
        assert "numpy onnxruntime tokenizers" in advice
        assert "tokenizer.json" in advice


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
