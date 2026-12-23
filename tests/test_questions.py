"""End-to-end offline cases for grouped reading, including cross-question mistakes."""
import argparse
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"skills/datasets-frontier-prefetch/scripts"))
import questions as q


class Questions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        t = Path(tmp.name)
        self.args = argparse.Namespace(root=t/"src", job=t/"job", source=t/"packets", size=4, retry=None)
        a = self.args
        a.root.mkdir()
        a.source.mkdir()
        self.first = dict(id=1, status="complete", answer="Max is 300", file="a.py", line=1, quote="limit = 300")
        self.next = dict(id=2, status="needs_context")
        for name, content in [("a","limit = 300"),("b","missing = True")]:
            (a.root/(name+".py")).write_text(content)
            (a.source/(name+".md")).write_text(q.meaning_packet.MARKER+"\n\n## Code chosen for this report, most relevant first\n\n### "+name+".py lines 1-1\n    1  "+content+"\n")
        info, code = q.pack(a)
        self.assertEqual((code, info["packets"]), (0,1))
        out = a.job/"out"
        out.mkdir()
        self.answer = out/"batch-0001.answer.md"
        self.answer.write_text(json.dumps([self.next,self.first]))
        (out/"results.jsonl").write_text(json.dumps({"answer":self.answer.name,"ok":True}))

    def test_exact_and_retry(self):
        result, code = q.check(self.args)
        self.assertEqual(code,0)
        self.assertEqual(result["counts"],dict(quote_checked=1,needs_context=1,invalid=0,non_code_citation=0))
        self.args.retry = self.args.job/"checked.json"
        self.args.retry.write_text(json.dumps(result))
        self.args.job = self.args.job.parent/"second"
        self.assertEqual(q.pack(self.args)[0]["questions"],1)
        self.assertIn("b.py",(self.args.job/"in/batch-0001.md").read_text())

    def test_bad_number_or_cross_question_or_duplicate_id(self):
        shown, ids = "quote not shown in packet", "missing, duplicate or unexpected id"
        # The duplicate case answers every id, so only the repeat is wrong; the last case shows a missing id alone.
        for name, rows, expected in (
                ("bad number", [self.first|dict(quote="limit = 30"),self.next], [("invalid",shown),("needs_context",None)]),
                ("cross question", [self.first,self.first|dict(id=2)], [("quote_checked",None),("invalid",shown)]),
                ("duplicate id", [self.first,self.first,self.next], [("invalid",ids)]*2),
                ("missing id", [self.first], [("invalid",ids)]*2)):
            with self.subTest(name):
                self.answer.write_text(json.dumps(rows))
                result, code = q.check(self.args)
                self.assertEqual(code,1)
                self.assertEqual([(r["status"],r.get("reason")) for r in result["results"]],expected)

    def test_failed_rerun_does_not_inherit_a_previous_success(self):
        for states, expected in [([True,False],1),([False,True],0)]:    # two successes: its own test, in the review file
            rows = [json.dumps({"answer":self.answer.name,"ok":ok}) for ok in states]
            (self.answer.parent/"results.jsonl").write_text("\n".join(rows))
            self.assertEqual(q.check(self.args)[1],expected)

    def test_stale_source_or_failed_launch(self):
        (self.args.root/"a.py").write_text("limit = 30")
        self.assertEqual(q.check(self.args)[1],1)
        (self.args.root/"a.py").write_text("limit = 300")
        (self.answer.parent/"results.jsonl").write_text(json.dumps({"answer":self.answer.name,"ok":False}))
        self.assertEqual(q.check(self.args)[1],1)

    def test_altered_input_or_receipt_cannot_verify_a_quote(self):
        file = self.args.job/"in/batch-0001.md"
        original = file.read_bytes()
        file.write_bytes(original + b"extra")
        self.assertEqual(q.check(self.args)[1], 1)
        file.write_bytes(original)
        self.assertEqual(q.check(self.args)[1], 0)
        receipt = {"answer": self.answer.name, "packet": "wrong.md", "ok": True}
        (self.answer.parent/"results.jsonl").write_text(json.dumps(receipt))
        self.assertEqual(q.check(self.args)[1], 1)


def grouped(case, files, replies):
    """Pack one meaning packet per (path, line) in files, answer with replies, and run check."""
    tmp = tempfile.TemporaryDirectory()
    case.addCleanup(tmp.cleanup)
    t = Path(tmp.name)
    args = argparse.Namespace(root=t/"src", job=t/"job", source=t/"packets", size=4, retry=None)
    args.source.mkdir()
    for n, (rel, content) in enumerate(files, 1):
        (args.root/rel).parent.mkdir(parents=True, exist_ok=True)
        (args.root/rel).write_text(content+"\n", encoding="utf8")
        shown = q.meaning_packet.code_packet.clip(content)
        (args.source/f"p{n}.md").write_text(q.meaning_packet.MARKER+"\n\n## Code chosen for this report, most relevant "
                                            f"first\n\n### {rel} lines 1-1\n    1  {shown}\n", encoding="utf8")
    q.pack(args)
    out = args.job/"out"
    out.mkdir()
    rows = [dict(id=i, status="complete", answer="x", file=rel, line=1, quote=quote)
            for i, (rel, quote) in enumerate(replies, 1)]
    (out/"batch-0001.answer.md").write_text(json.dumps(rows))
    (out/"results.jsonl").write_text(json.dumps({"answer": "batch-0001.answer.md", "ok": True}))
    return q.check(args)


class CitationKinds(unittest.TestCase):
    def test_test_readme_comment_and_docstring_citations_are_not_quote_checked(self):
        files = [("tests/test_a.py", "assert limit == 300"), ("README.md", "The limit is 300."),
                 ("a.py", "# limit = 300 by default"), ("b.py", '"""Limit is 300."""')]
        result, code = grouped(self, files, files)
        self.assertEqual([r["status"] for r in result["results"]], ["non_code_citation"] * 4)
        self.assertEqual(result["counts"], dict(quote_checked=0, needs_context=0, invalid=0, non_code_citation=4))
        self.assertEqual(code, 1)

    def test_implementation_line_is_still_quote_checked(self):
        files = [("src/a.py", "limit = 300"), ("include.h", "#define LIMIT 300")]
        result, code = grouped(self, files, files)
        self.assertEqual((result["counts"]["quote_checked"], code), (2, 0))

    def test_line_longer_than_the_clip_can_be_quote_checked(self):
        long = "pattern = '" + "ab" * 150 + "'"
        clipped = q.meaning_packet.code_packet.clip(long)
        prefix = long[:q.meaning_packet.code_packet.MAX_LINE_CHARS]
        for quote in (clipped, prefix, long):
            with self.subTest(quote=quote[-30:]):
                result, code = grouped(self, [("a.py", long)], [("a.py", quote)])
                self.assertEqual((result["results"][0]["status"], code), ("quote_checked", 0))
        result, code = grouped(self, [("a.py", long)], [("a.py", prefix + "zz'")])
        self.assertEqual((result["results"][0]["status"], code), ("invalid", 1))


if __name__=="__main__":
    unittest.main()
