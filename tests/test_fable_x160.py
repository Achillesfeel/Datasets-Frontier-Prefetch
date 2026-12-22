"""X160: a leading ~ in --model-dir or PREFETCH_MODEL_DIR is expanded to the home folder."""

import unittest

import direct_run

import importlib.util
from pathlib import Path
import sys

scripts = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts"
sys.path.insert(0, str(scripts))
spec = importlib.util.spec_from_file_location("meaning_packet", scripts / "meaning_packet.py")
mp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mp)


def test_x160_tilde_model_dir_is_expanded(tmp_path, monkeypatch):
    home = tmp_path / "home"
    model = home / "models" / "bge"
    model.mkdir(parents=True)
    (model / "model.onnx").write_bytes(b"onnx")
    (model / "tokenizer.json").write_text("{}", encoding="utf-8")
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)                      # no folder named "~" here
    monkeypatch.setenv("HOME", str(home))         # POSIX
    monkeypatch.setenv("USERPROFILE", str(home))  # Windows
    monkeypatch.delenv(mp.MODEL_ENV, raising=False)

    d, onnx = mp.model_dir("~/models/bge")
    assert onnx is not None, "a model under ~ was not found: the ~ was taken as a folder name"
    assert d == model
    assert onnx == model / "model.onnx"

    monkeypatch.setenv(mp.MODEL_ENV, "~/models/bge")
    d, onnx = mp.model_dir()
    assert onnx is not None
    assert d == model
    assert not any("a model in" in part for part in mp.missing_parts())


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
