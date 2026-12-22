import unittest

import direct_run

import argparse
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import questions as q


def test_g241_missing_input_file_is_named(tmp_path):
    wide = tmp_path / "wide"
    wide.mkdir()
    (wide / "a.md").write_text(
        q.meaning_packet.MARKER + "\n\n## Code chosen for this report, most relevant first\n\n"
        "### a.py lines 1-1\n    1  limit = 300\n", encoding="utf8")
    retry = tmp_path / "checked.json"
    retry.write_text(json.dumps({"results": [
        {"packet": "a.md", "status": "needs_context"},
        {"packet": "b.md", "status": "needs_context"}]}), encoding="utf8")
    args = argparse.Namespace(source=wide, job=tmp_path / "second", size=4, retry=retry)
    with pytest.raises(ValueError) as caught:
        q.pack(args)
    message = str(caught.value)
    assert "invalid or missing input file" in message
    assert "b.md" in message
    assert "wide" in message

    out = tmp_path / "job" / "out"
    out.mkdir(parents=True)
    with pytest.raises(ValueError) as caught:
        q.read(out, "results.jsonl")
    assert "results.jsonl" in str(caught.value)


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
