import unittest

import direct_run

import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"skills/datasets-frontier-prefetch/scripts"))
import questions as q


def test_h167_truncated_receipt_names_file_and_line(tmp_path, capsys):
    source = tmp_path/"packets"
    source.mkdir()
    job = tmp_path/"job"
    out = job/"out"
    out.mkdir(parents=True)
    manifest = {"batch-0001": [{"id": 1, "packet": "a.md", "sha256": "0"}],
                "batch-0002": [{"id": 2, "packet": "b.md", "sha256": "0"}]}
    (job/"manifest.json").write_text(json.dumps(manifest), encoding="utf8")
    good = json.dumps({"answer": "out/batch-0001.answer.md", "ok": True})
    (out/"results.jsonl").write_text(good + "\n" + '{"answer": "out/batch-0002.ans', encoding="utf8", newline="\n")
    with pytest.raises(SystemExit) as stop:
        q.main(["check", str(source), str(job), "--root", str(tmp_path)])
    assert stop.value.code == 2
    assert "results.jsonl line 2 is not valid JSON" in capsys.readouterr().err


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
