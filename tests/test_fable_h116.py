import unittest

import direct_run

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import lane


def test_h116_nul_path_row_is_not_confirmed(tmp_path, capsys):
    root, lane_dir = tmp_path / "root", tmp_path / "lane"
    root.mkdir()
    lane_dir.mkdir()
    (root / "ok.py").write_text("hello world\n", encoding="utf-8")
    (lane_dir / "LANE.json").write_text(json.dumps({"root": str(root), "state": "open"}), encoding="utf-8")
    findings = tmp_path / "findings.tsv"
    findings.write_bytes(b"a\x00b.py\t3\twords\nok.py\t1\thello world\n")
    # No LIVE.json, so every row is checked from disk. Before the fix this call raised ValueError.
    code = lane.main(["check", str(lane_dir), str(findings), "--out", str(tmp_path / "out.tsv")])
    out = json.loads(capsys.readouterr().out)
    assert code == lane.EXIT_NOT_CONFIRMED
    assert out["findings"] == 2
    bad, good = out["results"]
    assert bad["verdict"] == "NOT CONFIRMED" and bad["note"]
    assert good["path"] == "ok.py" and good["verdict"] == "CONFIRMED"


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
