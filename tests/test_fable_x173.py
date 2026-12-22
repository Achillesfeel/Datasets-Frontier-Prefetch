"""X173: a live holder whose root is another spelling of the same folder must not be refused."""

try:
    import numpy  # noqa: F401  loaded before any patch of sys.modules: dropped from there, it cannot load twice in one process
except ImportError:
    numpy = None
import unittest

import direct_run

import json
from pathlib import Path
import sys
import types

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import meaning_packet as mp  # noqa: E402


def test_x173_same_folder_other_spelling(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    (root / "sub").mkdir(parents=True)
    other = tmp_path / "other"
    other.mkdir()
    index = tmp_path / "index"
    index.mkdir()
    fake_count = types.SimpleNamespace(bind_root=lambda r, i, create=False: Path(r))
    monkeypatch.setitem(sys.modules, "count", fake_count)
    monkeypatch.setattr(mp, "ask_holder", lambda *args: {"changed_files": 0})

    # Windows paths already ignore case, so the POSIX mismatch is simulated with a spelling
    # that differs as a string on every platform but is the same folder on disk.
    spelled = root / "sub" / ".."
    assert Path(str(spelled)) != root and spelled.samefile(root)
    live = index / "LIVE.json"
    live.write_text(json.dumps({"root": str(spelled), "card": "cpu"}), encoding="utf-8")
    assert mp.build_live(root, index, [], tmp_path / "out", 24000, 0) == []

    # A holder of a different folder, or of one that is gone, is still refused.
    for wrong in (other, tmp_path / "missing"):
        live.write_text(json.dumps({"root": str(wrong), "card": "cpu"}), encoding="utf-8")
        with pytest.raises(ValueError, match="another root"):
            mp.build_live(root, index, [], tmp_path / "out", 24000, 0)


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
