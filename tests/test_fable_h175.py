import unittest

import direct_run

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import numpy as np
import save


def test_h175_manifest_replace_retried(tmp_path, monkeypatch):
    monkeypatch.setattr(save.atexit, "register", lambda f: f)
    monkeypatch.setattr("time.sleep", lambda s: None)
    real, fails = os.replace, []

    def replace(src, dst):
        # a reader holds manifest.json open for the first two attempts, as on Windows
        if Path(dst).name == "manifest.json" and len(fails) < 2:
            fails.append(1)
            raise PermissionError(13, "Access is denied")
        return real(src, dst)

    monkeypatch.setattr(save.os, "replace", replace)
    s = save.Saver(tmp_path, "m", 8)
    s.add(["a", "b"], np.ones((2, 4), dtype=np.float32), ["x", "y"])
    s.add_file({"p": "f.py", "s": 1, "m": 1, "c": [[1, 2, "a"], [3, 4, "b"]]})
    s.close()                                # current code: PermissionError escapes here
    assert len(fails) == 2
    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["shards"] == [1]
    assert manifest["vectors"] == 2
    assert manifest["files"] == 1
    assert '"f.py"' in (tmp_path / "files.jsonl").read_text(encoding="utf-8")


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
