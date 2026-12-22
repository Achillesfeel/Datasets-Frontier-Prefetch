import unittest

import direct_run

import json
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import save


class CutTexts(list):
    """Stands in for Ctrl-C arriving inside add(): the second row's text never gets appended."""

    def append(self, item):
        if len(self) >= 1:
            raise KeyboardInterrupt
        super().append(item)


def test_h173_interrupted_add_writes_equal_lengths(tmp_path, monkeypatch):
    monkeypatch.setattr(save.atexit, "register", lambda f: None)
    s = save.Saver(tmp_path, "model", 128)
    s.texts = CutTexts()
    vectors = [np.ones(4, dtype=np.float32), np.zeros(4, dtype=np.float32)]
    with pytest.raises(KeyboardInterrupt):
        s.add(["aaa", "bbb"], vectors, ["first", "second"])
    assert len(s.rows) == 2 and len(s.texts) == 1    # the state Ctrl-C leaves behind

    s.close()                                        # the dump at process end

    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["shards"] == [1]
    texts, vectors_name, hashes = save.shard_files(1)
    vec = np.load(tmp_path / vectors_name)
    names = (tmp_path / hashes).read_text(encoding="ascii").split()
    bodies = json.loads((tmp_path / texts).read_text(encoding="utf-8"))
    assert len(vec) == len(names) == len(bodies) == 1
    assert names == ["aaa"] and bodies == ["first"]
    assert manifest["vectors"] == 1


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
