import unittest

import direct_run

import argparse
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import questions as q


def test_g243_fenced_or_bom_array_is_accepted(tmp_path):
    args = argparse.Namespace(root=tmp_path / "src", job=tmp_path / "job", source=tmp_path / "packets", size=4, retry=None)
    args.root.mkdir()
    args.source.mkdir()
    for name, content in [("a", "limit = 300"), ("b", "missing = True")]:
        (args.root / (name + ".py")).write_text(content)
        (args.source / (name + ".md")).write_text(
            q.meaning_packet.MARKER + "\n\n## Code chosen for this report, most relevant first\n\n### "
            + name + ".py lines 1-1\n    1  " + content + "\n")
    info, code = q.pack(args)
    assert (code, info["packets"]) == (0, 1)
    replies = [dict(id=2, status="needs_context"),
               dict(id=1, status="complete", answer="Max is 300", file="a.py", line=1, quote="limit = 300")]
    out = args.job / "out"
    out.mkdir()
    answer = out / "batch-0001.answer.md"
    (out / "results.jsonl").write_text(json.dumps({"answer": answer.name, "ok": True}))
    expected = dict(quote_checked=1, needs_context=1, invalid=0, non_code_citation=0)
    for wrapped in ("```json\n" + json.dumps(replies) + "\n```\n",
                    "```\n" + json.dumps(replies, indent=1) + "\n```",
                    "\ufeff" + json.dumps(replies)):
        answer.write_text(wrapped, encoding="utf8")
        result, code = q.check(args)
        assert result["counts"] == expected, result["results"]
        assert code == 0
    ids = [{"id": 1}]
    for bad in ("Here is the array:\n[{\"id\": 1}]",
                "```json\n[{\"id\": 1}]\n```\n```json\n[{\"id\": 1}]\n```",
                "```json\n[{\"id\": 1, \"id\": 1}]\n```"):
        with pytest.raises(ValueError):
            q.parse_group(bad, ids)


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
