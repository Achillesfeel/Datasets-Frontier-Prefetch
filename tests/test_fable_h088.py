import unittest

import direct_run

import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import holder


class FakeSaver:
    rows = []

    def __init__(self):
        self.removed = []

    def remove_files(self, rels):
        self.removed.extend(rels)

    def add_file(self, r):
        pass


def test_h088_file_indexed_during_walk_is_not_dropped(tmp_path, monkeypatch):
    held = object.__new__(holder.Held)
    held.root, held.dir = tmp_path, tmp_path
    held.lock, held.refresh_lock = threading.RLock(), threading.Lock()
    held.files, held.where, held.small = {}, {}, {}
    held.refreshing, held.last_refresh, held.refreshed_at = False, None, None
    held.saver = FakeSaver()
    held._set_file({"p": "kept.py", "s": 1, "m": 1, "c": []})
    held._set_file({"p": "dead.py", "s": 1, "m": 1, "c": []})      # indexed before the walk, no longer on disk

    def walk(root, prune=None, skipped=None):
        # The walk has passed the folder; a /lines question now indexes a new file there (current -> _reindex).
        held._set_file({"p": "late.py", "s": 3, "m": 5, "c": []})
        return iter([("kept.py", 1, 1, False)])

    monkeypatch.setattr(holder.count, "walk", walk)
    out = held.refresh()

    assert "late.py" in held.files, "a file indexed during the walk was dropped as deleted"
    assert held.saver.removed == ["dead.py"]
    assert "dead.py" not in held.files
    assert out["deleted_files"] == 1


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
