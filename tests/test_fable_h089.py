import unittest

import direct_run

import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import holder


class FakeSaver:
    rows = []

    def remove_files(self, gone):
        pass

    def add_file(self, r):
        pass


def test_h089_refresh_reports_unreadable_changed_file(tmp_path, monkeypatch):
    (tmp_path / "a.py").write_text("x = 2\n", encoding="utf-8")
    old = {"p": "a.py", "s": 1, "m": 1, "c": []}

    held = holder.Held.__new__(holder.Held)
    held.root = tmp_path
    held.lock = threading.RLock()
    held.refresh_lock = threading.Lock()
    held.refreshing = False
    held.last_refresh = held.refreshed_at = None
    held.files, held.where, held.small = {"a.py": old}, {}, {}
    held.saver = FakeSaver()

    def walk(root, **kw):
        yield "a.py", 6, 2, False

    def locked(self):
        raise PermissionError(13, "held open by another program")

    monkeypatch.setattr(holder.count, "walk", walk)
    monkeypatch.setattr(holder.mp, "CODE", {".py"})
    monkeypatch.setattr(holder.mp, "MAX_FILE_BYTES", 1_000_000)
    monkeypatch.setattr(Path, "read_bytes", locked)

    out = held.refresh()

    assert out["changed_files"] == 1
    assert out["new_chunks"] == 0
    assert held.files["a.py"] is old          # the index still holds the old record
    assert out.get("unreadable_files") == 1   # and the answer must say so


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
