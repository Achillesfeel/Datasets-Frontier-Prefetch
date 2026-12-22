import unittest

import direct_run

import atexit
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import numpy as np
import save


def test_h174_restart_removes_merged_shard_files(tmp_path, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(save, "MERGE_AT", 2)
        m.setattr(save.Saver, "_remove", lambda self, name: False)   # another program has the old files open
        s = save.Saver(tmp_path, "model", 8)
        for h in ("a", "b"):
            s.add([h], [np.zeros(4, dtype=np.float32)], ["text " + h])
            s._write(1)
        s.close()
        atexit.unregister(s.close)
    assert s.manifest["shards"] == [3]                # the two small shards were merged into shard 3
    old = [name for n in (1, 2) for name in save.shard_files(n)]
    assert all((tmp_path / name).is_file() for name in old)      # and their files were left behind

    again = save.Saver(tmp_path, "model", 8)
    again.close()
    atexit.unregister(again.close)
    left = [name for name in old if (tmp_path / name).exists()]
    assert left == [], f"merged shard files not removed on restart: {left}"
    assert again.known == {"a", "b"}
    assert all((tmp_path / name).is_file() for name in save.shard_files(3))


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
