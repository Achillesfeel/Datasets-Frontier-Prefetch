import unittest

import direct_run

import os
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import meaning_packet as mp  # noqa: E402


def test_x172_report_typed_in_other_case_is_excluded(tmp_path, monkeypatch):
    root = tmp_path / "app"
    (root / "notes").mkdir(parents=True)
    (root / "gate.py").write_text("def allow(target):\n    return target.startswith('job/')\n", encoding="utf-8")
    (root / "notes" / "bug.md").write_text("The allow gate lets a wrong target through.\n", encoding="utf-8")
    (root / "notes" / "other.md").write_text("Notes about the allow gate and its target.\n", encoding="utf-8")
    typed = root / "Notes" / "bug.md"          # the same file, typed in another letter case
    if not typed.exists():
        pytest.skip("needs a case-insensitive volume")
    # On macOS resolve() keeps the case the user typed; Windows restores the case on disk. Simulate macOS.
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False: Path(os.path.abspath(self)))
    seen = []
    real = mp.chunks

    def spy(*args, **kwargs):
        got = real(*args, **kwargs)
        seen.extend(got)
        return got

    monkeypatch.setattr(mp, "chunks", spy)
    mp.build_all(root, [typed], tmp_path / "out", 24000, 0)
    rels = {c[0].lower() for c in seen}
    assert "notes/other.md" in rels            # the folder is indexed
    assert "notes/bug.md" not in rels          # the report itself is not


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
