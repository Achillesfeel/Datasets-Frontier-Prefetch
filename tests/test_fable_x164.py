import unittest

import direct_run

import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import meaning_packet as mp


def test_x164_mixed_case_model_counts_by_content(tmp_path):
    folder = tmp_path / "model"
    folder.mkdir()
    weights = folder / "Model.onnx"
    weights.write_bytes(b"weights")
    (folder / "tokenizer.json").write_text("{}", encoding="utf-8")
    e = object.__new__(mp.Embedder)           # no model, runtime or tokenizer needed for identity()
    e.pool, e.device, e.batch, e.runtime = "cls", "cpu", 16, "1 1"
    # What model_dir returns on a file system that ignores case: the lower-case spelling of the path.
    e.folder, e.onnx = folder, folder / "model.onnx"
    before = e.identity()
    stat = weights.stat()
    os.utime(weights, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))
    assert e.identity() == before, "the same weights with a new mtime must keep the same identity"
    weights.write_bytes(b"changed")
    assert e.identity() != before, "replaced weights must change the identity"


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
