import unittest

import direct_run

import json
import os
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import packet


def test_x181_named_path_keeps_disk_spelling(tmp_path, monkeypatch, capsys):
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "src" / "utils.py").write_text("".join(f"line {i}\n" for i in range(1, 61)), encoding="utf-8")
    (root / "tests" / "test_utils.py").write_text("import utils\n", encoding="utf-8")
    if not (root / "SRC" / "Utils.py").is_file():
        pytest.skip("needs a volume that ignores case")
    brief = tmp_path / "brief.md"
    brief.write_text("Fix src/Utils.py:10 and src/utils.py:40. See Tests/test_utils.py.\n", encoding="utf-8")
    # POSIX resolve() keeps the spelling it is given; Windows corrects it. Simulate the POSIX behaviour here.
    monkeypatch.setattr(packet.Path, "resolve", lambda self, strict=False: type(self)(os.path.abspath(self)))
    code = packet.main(["--root", str(root), "--brief", str(brief), "--span", "5"])
    row = json.loads(capsys.readouterr().out)[0]
    assert code == 0, row
    assert row["files"] == ["src/utils.py", "tests/test_utils.py"]
    assert row["tests"] == []
    text = (tmp_path / "PREFETCH.md").read_text(encoding="utf-8")
    assert "Utils.py" not in text
    assert "Tests/" not in text


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
