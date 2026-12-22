import unittest

import direct_run

import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import holder  # noqa: E402


def test_h091_wrong_case_skip_folder_is_respelled(tmp_path, monkeypatch):
    """An indexed Venv/tool.py asked for as venv/tool.py must be respelled, as any other wrong-case path is."""
    assert "venv" in holder.mp.folder_packet.packet.SKIP_FOLDERS
    (tmp_path / "Venv").mkdir()
    (tmp_path / "Venv" / "tool.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "Venv" / "other.py").write_text("y = 2\n", encoding="utf-8")
    # Stand in for a disk that ignores case (Windows), so the test means the same on every system.
    monkeypatch.setattr(holder.os.path, "samefile", lambda a, b: str(a).lower() == str(b).lower())
    held = holder.Held.__new__(holder.Held)
    held.root, held.lock = tmp_path, threading.RLock()
    held.files = {"Venv/tool.py": {"p": "Venv/tool.py", "s": 6, "m": 0, "c": []}}
    assert held.readable("Venv/tool.py")
    assert held.spelled("venv/tool.py") == "Venv/tool.py"
    assert held.spelled("VENV\\TOOL.PY") == "Venv/tool.py"
    # A file in the same folder that was never indexed stays refused and is not respelled.
    assert held.spelled("venv/other.py") == "venv/other.py"
    assert not held.readable("venv/other.py")


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
