import unittest

import direct_run

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import numpy as np
import save


def test_h176_newest_record_is_last_in_journal(tmp_path, monkeypatch):
    monkeypatch.setattr(save.atexit, "register", lambda f: f)   # no dump at process end after tmp_path is gone
    folder = tmp_path / "index"
    vec = np.zeros(4, dtype=np.float32)

    first = save.Saver(folder, "model", 8)
    first.add(["a"], [vec], ["text a"])
    first.close()                                    # chunk "a" is now in a listed shard

    s = save.Saver(folder, "model", 8)
    assert "a" in s.known
    s.add(["b"], [vec], ["text b"])                  # chunk "b" is still pending
    s.add_file({"p": "f.py", "s": 2, "m": 2, "c": [[1, 2, "b"]]})   # version 2 waits for "b"
    s.add_file({"p": "f.py", "s": 3, "m": 3, "c": [[1, 2, "a"]]})   # version 3 needs only "a": ready
    s.close()

    last = None
    for line in (folder / "files.jsonl").read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        if r["p"] == "f.py":
            last = r
    assert last is not None
    assert (last["s"], last["m"]) == (3, 3), f"the older record was written last: {last}"
    assert last["c"] == [[1, 2, "a"]]
    assert s.done["f.py"] == (3, 3)

    again = save.Saver(folder, "model", 8)           # what a restart loads
    assert again.done["f.py"] == (3, 3)


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
