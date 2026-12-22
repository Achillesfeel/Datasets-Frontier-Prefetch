import unittest

import direct_run

import atexit
import json
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import save


def test_h178_failed_last_shard_still_commits(tmp_path, monkeypatch):
    monkeypatch.setattr(save, "SHARD_ROWS", 2)
    s = save.Saver(tmp_path, "model", 8)
    v = np.ones(4, dtype=np.float32)
    s.add(["h1", "h2"], [v, v], ["t1", "t2"])           # a full shard: written and listed at once
    s.add_file({"p": "a.py", "s": 1, "m": 1, "c": [[1, 2, "h1"]]})   # all chunks on disk: ready
    s.add(["h3"], [v], ["t3"])                          # the part-filled shard left for close()

    real, state = save.os.replace, {"fail": True}

    def replace(src, dst):
        if state["fail"] and "manifest" not in Path(dst).name:
            raise PermissionError("file held by another program")
        return real(src, dst)

    monkeypatch.setattr(save.os, "replace", replace)
    try:
        with pytest.raises(PermissionError):
            s.close()
        journal = tmp_path / "files.jsonl"
        text = journal.read_text(encoding="utf-8") if journal.is_file() else ""
        assert '"a.py"' in text, "the ready record was dropped when the last shard write failed"
        assert not s.closed, "a failed close must be retryable"

        state["fail"] = False
        s.close()
        assert s.closed
        shards = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))["shards"]
        assert shards == [1, 2]
        assert (tmp_path / "hashes-00002.txt").read_text(encoding="ascii").split() == ["h3"]
    finally:
        atexit.unregister(s.close)


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
