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
        self.assertEqual(result["counts"],dict(quote_checked=1,needs_context=1,invalid=0))
        self.args.retry = self.args.job/"checked.json"
        self.args.retry.write_text(json.dumps(result))
        self.args.job = self.args.job.parent/"second"
        self.assertEqual(q.pack(self.args)[0]["questions"],1)
        self.assertIn("b.py",(self.args.job/"in/batch-0001.md").read_text())

    def test_bad_number_or_cross_question_or_duplicate_id(self):
        for rows in ([self.first|dict(quote="limit = 30"),self.next],
                     [self.first,self.first|dict(id=2)], [self.first,self.first], [self.first]):
            self.answer.write_text(json.dumps(rows))
            self.assertEqual(q.check(self.args)[1],1)

    def test_failed_rerun_does_not_inherit_a_previous_success(self):
        for states, expected in [([True,False],1),([False,True],0),([True,True],1)]:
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


if __name__=="__main__":
    unittest.main()
