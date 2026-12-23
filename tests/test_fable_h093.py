"""H093: a path typed in another case must map to the one record the disk's spelling has.

A case-insensitive POSIX volume is imitated: Main.py opens the same file as main.py (a hard link where the
volume is case-sensitive), the folder listing shows only main.py, and resolve() keeps the case as typed.
"""

import unittest

import direct_run

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import holder


def test_h093_wrong_case_gets_disk_spelling(tmp_path, monkeypatch):
    (tmp_path / "main.py").write_text("x = 1\n", encoding="utf-8")
    try:
        os.link(tmp_path / "main.py", tmp_path / "Main.py")
    except OSError:
        pass                                  # a case-insensitive volume: the name already opens the file
    if not (tmp_path / "Main.py").exists():   # the link was refused for another reason: nothing here imitates the volume
        raise unittest.SkipTest("volume is case-sensitive and has no hard links")
    real = os.listdir
    monkeypatch.setattr(os, "listdir", lambda p=".": [n for n in real(p) if n != "Main.py"])
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False: Path(os.path.abspath(self)))
    held = holder.Held.__new__(holder.Held)
    held.root = tmp_path
    held.files = {"main.py": {"p": "main.py", "s": 6, "m": 0, "c": []}}
    assert held.spelled("Main.py") == "main.py"


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
