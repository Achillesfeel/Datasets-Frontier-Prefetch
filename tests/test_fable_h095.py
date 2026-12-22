import unittest

import direct_run

import sys
import threading
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import holder


class CountedList(list):
    walks = 0

    def __iter__(self):
        self.walks += 1
        return super().__iter__()


def test_h095_rows_cached_when_not_kept(monkeypatch):
    # Few chunks (at most CANDIDATES) whose text is over CACHE_CHARS: the full result is not kept.
    monkeypatch.setattr(holder, "CACHE_CHARS", 10)
    h = object.__new__(holder.Held)
    h.lock = threading.RLock()
    h.small = {}
    h.terms = holder.mp.TermCounts(holder.TERM_CHARS)
    h.device = "cpu"
    h.files = {"a.py": {"p": "a.py", "s": 1, "m": 1, "c": [[1, 2, "h1"], [3, 4, "h2"]]}}
    h.hashes = CountedList(["h1", "h2"])
    h.texts = ["a.py\ndef alpha():\n    return 1", "a.py\ndef beta():\n    return 2"]
    h.row = {"h1": 0, "h2": 1}
    h.where = {"h1": [("a.py", 1, 2)], "h2": [("a.py", 3, 4)]}
    h.vec = np.array([[1.0, 0.0], [0.5, 0.5]], dtype=np.float32)
    h.embed = lambda texts: np.array([[1.0, 0.0]], dtype=np.float32)

    first = h.ranked("alpha return", 10000)
    assert first["searched"] == 2
    assert h.small.get(False) is None          # too large to keep, as the finding describes
    assert h.hashes.walks == 1

    second = h.ranked("alpha return", 10000)
    assert second == first
    # The list of permitted chunks is cached, so the second call does not walk every hash again.
    assert h.hashes.walks == 1

    h._set_file({"p": "a.py", "deleted": True})   # a change still drops the cache
    assert h.ranked("alpha return", 10000) == {"chunks": [], "searched": 0, "ran_on": "cpu"}


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
