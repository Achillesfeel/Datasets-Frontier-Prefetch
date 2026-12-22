import unittest

import direct_run

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import questions as q


def test_g245_distinct_invalid_reasons(tmp_path):
    args = argparse.Namespace(root=tmp_path / "src", job=tmp_path / "job", source=tmp_path / "packets", size=4, retry=None)
    args.root.mkdir()
    args.source.mkdir()
    (tmp_path / "other").mkdir()
    (args.root / "a.py").write_text("limit = 300")
    (args.source / "a.md").write_text(
        q.meaning_packet.MARKER + "\n\n## Code chosen for this report, most relevant first\n\n"
        "### a.py lines 1-1\n    1  limit = 300\n")
    assert q.pack(args)[1] == 0
    out = args.job / "out"
    out.mkdir()
    answer = out / "batch-0001.answer.md"
    reply = dict(id=1, status="complete", answer="Max is 300", file="a.py", line=1, quote="limit = 300")
    answer.write_text(json.dumps([reply]))
    (out / "results.jsonl").write_text(json.dumps({"answer": answer.name, "ok": True}))

    def reason():
        result, code = q.check(args)
        row = result["results"][0]
        assert (code, row["status"]) == (1, "invalid")
        return row["reason"]

    assert q.check(args)[1] == 0
    # Wrong but existing --root: the quote is in the packet, the file is not under the root.
    args.root = tmp_path / "other"
    assert reason() == "file not found under --root"
    # Right root, source edited after packing.
    args.root = tmp_path / "src"
    (args.root / "a.py").write_text("limit = 400")
    assert reason() == "source line changed since packing"
    # A quote the packet never showed.
    reply["quote"] = "limit = 999"
    answer.write_text(json.dumps([reply]))
    assert reason() == "quote not shown in packet"


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
