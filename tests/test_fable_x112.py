"""X112: spelled() must return the disk's spelling even where Path.resolve() keeps the typed case (macOS).

On Windows resolve() corrects the case by itself, so the macOS behaviour is simulated by patching Path.resolve
to keep the path as typed. The volume must be case-insensitive, as on macOS and Windows.
"""

import unittest

import direct_run

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import holder  # noqa: E402


def test_x112_spelled_takes_case_from_listing(tmp_path, monkeypatch):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("x = 1\n", encoding="utf-8")
    if not (tmp_path / "SRC" / "Main.py").exists():
        pytest.skip("needs a case-insensitive volume, as macOS and Windows have")
    # macOS: resolve() follows symlinks only and keeps the case that was typed.
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False: Path(os.path.abspath(self)))
    held = holder.Held.__new__(holder.Held)
    held.root = tmp_path
    held.files = {"src/main.py": {"p": "src/main.py", "s": 6, "m": 0, "c": []}}
    assert held.readable("SRC/Main.py")
    # Before the fix this is 'SRC/Main.py', which misses the index and gets a second record.
    assert held.spelled("SRC/Main.py") == "src/main.py"
    assert held.spelled("SRC/Main.py") in held.files
    assert held.spelled("src/main.py") == "src/main.py"


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
