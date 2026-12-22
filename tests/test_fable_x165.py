import unittest

import direct_run

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import meaning_packet as mp


def make_embedder(folder):
    e = object.__new__(mp.Embedder)       # no model, runtime or tokenizer is loaded
    e.pool, e.device, e.batch, e.runtime = "cls", "cpu", 16, "1.0 1.0"
    e.folder, e.onnx = folder, folder / "model.onnx"
    return e


def test_x165_finder_metadata_keeps_identity(tmp_path):
    (tmp_path / "model.onnx").write_bytes(b"model")
    (tmp_path / "tokenizer.json").write_text("{}", encoding="utf-8")
    (tmp_path / "weights.bin").write_bytes(b"weights")
    e = make_embedder(tmp_path)
    before = e.identity()

    # What macOS leaves behind when the folder is opened in Finder, or sits on exFAT or a network volume.
    (tmp_path / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")
    (tmp_path / "._model.onnx").write_bytes(b"\x00\x05\x16\x07")
    (tmp_path / "._weights.bin").write_bytes(b"\x00\x05\x16\x07")
    assert e.identity() == before, "Finder metadata must not change the vector cache key"

    # A real weights file of any name still counts.
    (tmp_path / "weights.bin").write_bytes(b"other weights, another size")
    assert e.identity() != before


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
