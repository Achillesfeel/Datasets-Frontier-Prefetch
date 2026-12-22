import unittest

import direct_run

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import packet


def test_x182_unreadable_test_file_is_skipped(tmp_path, monkeypatch, capsys):
    root = tmp_path / "repo"
    (root / "tests").mkdir(parents=True)
    (root / "app.py").write_text("def run():\n    return 1\n", encoding="utf-8")
    (root / "tests" / "test_app.py").write_text("import app\n", encoding="utf-8")
    (root / "tests" / "test_db.py").write_text("import db\n", encoding="utf-8")
    brief = tmp_path / "brief.md"
    brief.write_text("Fix app.py:1\n", encoding="utf-8")
    real = Path.read_bytes

    def read_bytes(self):
        # What a root-owned, mode 600 file does on Linux or macOS: stat works, the read does not.
        if self.name == "test_db.py":
            raise PermissionError(13, "Permission denied", str(self))
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    code = packet.main(["--root", str(root), "--brief", str(brief)])
    rows = json.loads(capsys.readouterr().out)
    assert rows[0]["error"] == "", rows
    assert rows[0]["ok"] is True
    assert code == 0
    assert rows[0]["files"] == ["app.py"]
    assert rows[0]["tests"] == ["tests/test_app.py"]
    assert (tmp_path / "PREFETCH.md").is_file()


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
