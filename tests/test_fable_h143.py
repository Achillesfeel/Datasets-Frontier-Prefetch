import unittest

import direct_run

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import packet


def test_h143_secrets_folder_refused(tmp_path, capsys):
    root = tmp_path / "repo"
    (root / "secrets").mkdir(parents=True)
    (root / ".secrets").mkdir()
    (root / "app.py").write_text("print('hello')\n", encoding="utf-8")
    (root / "secrets" / "prod.yaml").write_text("password: hunter2-prod\n", encoding="utf-8")
    (root / ".secrets" / "db.json").write_text('{"pw": "hunter2-db"}\n', encoding="utf-8")
    brief = tmp_path / "brief.md"
    brief.write_text("Fix app.py:1 and check secrets/prod.yaml:1 and .secrets/db.json\n", encoding="utf-8")
    out = tmp_path / "PREFETCH.md"

    code = packet.main(["--root", str(root), "--brief", str(brief), "--out", str(out)])
    capsys.readouterr()

    assert code == 0
    text = out.read_text(encoding="utf-8")
    assert "hunter2-prod" not in text
    assert "hunter2-db" not in text
    assert "`secrets/prod.yaml:1`: " + packet.SECRET_REASON in text
    assert "`.secrets/db.json`: " + packet.SECRET_REASON in text
    assert packet.locate(root.resolve(), "secrets/prod.yaml") == (None, packet.SECRET_REASON)
    assert packet.walk(root.resolve()) == ["app.py"]


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
