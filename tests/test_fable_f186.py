import unittest

import direct_run

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import lane


def test_f186_open_refuses_mean_suffix(tmp_path, monkeypatch, capsys):
    root = tmp_path / "root"
    root.mkdir()
    (root / "a.py").write_text("x = 1\n", encoding="utf-8")
    where = tmp_path / "lane"
    monkeypatch.setenv("PREFETCH_MODEL_DIR", str(tmp_path / "models" / "jina-code@mean"))
    code = lane.main(["open", str(root), str(where)])
    out = json.loads(capsys.readouterr().out)
    assert code == lane.EXIT_USAGE, out
    assert "@mean" in out["error"] and "cls" in out["error"]
    assert not (where / "LANE.json").exists()


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
