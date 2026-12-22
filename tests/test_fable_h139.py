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

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import meaning_packet as mp


def test_h139_live_leaves_out_reports(tmp_path, monkeypatch):
    root = tmp_path / "project"
    (root / "app").mkdir(parents=True)
    (root / "reports").mkdir()
    code = "def average(rows):\n    total = sum(r['n'] for r in rows)\n    return total / len(rows)"
    (root / "app" / "report.py").write_text(code + "\n", encoding="utf-8", newline="\n")
    report = root / "reports" / "bug.md"
    report.write_text("the average of the rows is wrong\n", encoding="utf-8", newline="\n")
    index = tmp_path / "index"
    index.mkdir()
    (index / "LIVE.json").write_text(json.dumps({"root": str(root.resolve()), "card": "cpu"}), encoding="utf-8")
    fake_count = types.SimpleNamespace(bind_root=lambda r, i, create=False: Path(r).resolve())
    monkeypatch.setitem(sys.modules, "count", fake_count)
    asked = []

    def fake_holder(live_index, path, payload):
        asked.append((path, payload))
        if path == "/refresh":
            return {"changed_files": 0}
        return {"searched": 2, "chunks": [["reports/bug.md", 1, 1, "the average of the rows is wrong"],
                                           ["app/report.py", 1, 3, code]]}

    monkeypatch.setattr(mp, "ask_holder", fake_holder)
    out_dir = tmp_path / "out"
    rows = mp.build_live(root, str(index), [report], out_dir, 24000, 0)
    assert rows[0]["ok"], rows
    packet = (out_dir / "bug.md").read_text(encoding="utf-8")
    assert "### app/report.py" in packet
    assert "### reports/bug.md" not in packet, "the report's own text was ranked into its packet"
    chunk_calls = [payload for path, payload in asked if path == "/chunks"]
    assert chunk_calls and chunk_calls[0]["max_bytes"] > 24000


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
