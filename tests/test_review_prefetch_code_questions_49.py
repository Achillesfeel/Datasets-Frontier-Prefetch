"""Offline cases for review items C573, C577, C578 and C580 in questions.py. All behavioural."""
import argparse
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"skills/datasets-frontier-prefetch/scripts"))
import questions as q


class Job(unittest.TestCase):
    """Two packets in one batch: a.js is answered with a quote, b.js needs context."""
    CODE = "/* istanbul ignore next */ export function charge() {"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        t = Path(tmp.name)
        self.args = argparse.Namespace(root=t/"src", job=t/"job", source=t/"packets", size=1, retry=None)
        a = self.args
        a.root.mkdir()
        a.source.mkdir()
        for name, content in [("a", self.CODE), ("b", "missing = true;")]:
            (a.root/(name+".js")).write_text(content)
            (a.source/(name+".md")).write_text(
                q.meaning_packet.MARKER+"\n\n## Code chosen for this report, most relevant first\n\n### "
                + name+".js lines 1-1\n    1  "+content+"\n")
        self.assertEqual(q.pack(a)[0]["packets"], 2)
        self.out = a.job/"out"
        self.out.mkdir()
        first = dict(id=1, status="complete", answer="charge is exported", file="a.js", line=1, quote=self.CODE)
        (self.out/"batch-0001.answer.md").write_text(json.dumps([first]))
        (self.out/"batch-0002.answer.md").write_text(json.dumps([dict(id=2, status="needs_context")]))
        self.good = [{"answer": "batch-0001.answer.md", "packet": "batch-0001.md", "ok": True},
                     {"answer": "batch-0002.answer.md", "packet": "batch-0002.md", "ok": True}]
        self.receipts(*self.good)

    def receipts(self, *rows):
        (self.out/"results.jsonl").write_text("\n".join(json.dumps(r) for r in rows))

    def statuses(self):
        return [r["status"] for r in q.check(self.args)[0]["results"]]

    def test_reveals_c573_retry_with_nothing_left_blames_the_packet_folder(self):
        self.args.retry = self.args.job/"checked.json"
        self.args.retry.write_text(json.dumps(
            {"results": [{"packet": "a.md", "status": "quote_checked"}]}))
        self.args.job = self.args.job.parent/"second"
        with self.assertRaises(ValueError) as caught:
            q.pack(self.args)
        print("PROOF_REACHED", flush=True)
        self.assertIn("nothing to retry", str(caught.exception))
        self.assertNotIn("distinct packet", str(caught.exception))
        self.assertFalse(self.args.job.exists())

    def test_c573_empty_packet_folder_keeps_its_own_message(self):
        self.args.source = self.args.source.parent/"empty"
        self.args.source.mkdir()
        self.args.job = self.args.job.parent/"second"
        with self.assertRaisesRegex(ValueError, "at least one distinct packet"):
            q.pack(self.args)

    def test_reveals_c577_code_after_a_closed_block_comment_is_called_a_comment(self):
        result = q.check(self.args)[0]["results"][0]
        print("PROOF_REACHED", flush=True)
        self.assertEqual(result["status"], "quote_checked")

    def test_reveals_c577_prefix_alone_makes_a_comment(self):
        code = ['/* static */ int run(void) {', '/* a */ /* b */ x = 1;']
        print("PROOF_REACHED", flush=True)
        for text in code:
            self.assertFalse(q.comment("a.c", text), text)
            self.assertFalse(q.comment("a.c", text, [text], 1), text)
        py = ['"""x""".strip() or run()', "'''a''' + name"]
        for text in py:
            self.assertFalse(q.comment("a.py", text, [text], 1), text)

    def test_c577_real_comments_stay_comments(self):
        for text in ("/* only a comment */", "/* opens and runs on", "/* a */ /* b */", "/* a */ // b", "// plain"):
            self.assertTrue(q.comment("a.c", text), text)
            self.assertTrue(q.comment("a.c", text, [text], 1), text)
        lines = ["def f():", '    """Docstring."""', "    return 1", '"""', "loose", '"""']
        for line in (2, 4, 5, 6):
            self.assertTrue(q.comment("a.py", lines[line-1], lines, line), line)
        self.assertTrue(q.comment("a.py", '"""Docstring."""'))     # no file lines: the prefix still decides
        self.assertFalse(q.comment("a.py", lines[2], lines, 3))

    BLOCKS = {
        "a.ps1": ["<#", ".SYNOPSIS", "Charges the card.", "#>", "function Charge { 1 }"],
        "a.psm1": ["<#", ".SYNOPSIS", "Charges the card.", "#>", "function Charge { 1 }"],
        "a.rb": ["=begin", "Charges the card.", "limit = 300", "=end", "limit = 300"],
        "a.lua": ["--[[", "Charges the card.", "limit = 300", "]]", "limit = 300"],
        "a.hs": ["{-", "Charges the card.", "limit = 300", "-}", "limit = 300"],
    }

    def test_reveals_c578_inner_lines_of_other_block_comments_pass_as_code(self):
        print("PROOF_REACHED", flush=True)
        for rel, lines in self.BLOCKS.items():
            for line in (1, 2, 3, 4):
                self.assertTrue(q.comment(rel, lines[line-1], lines, line), (rel, line))
            self.assertFalse(q.comment(rel, lines[4], lines, 5), rel)

    def test_c578_code_beside_those_marks_stays_code(self):
        for rel, lines, code in (("a.ps1", ["<# note #> $limit = 300", "$limit = 300"], (1, 2)),
                                 ("a.ps1", ["<#", "note", "#> $limit = 300"], (3,)),
                                 ("a.hs", ["{-# LANGUAGE OverloadedStrings #-}", "limit = 300"], (1, 2)),
                                 ("a.hs", ["{- note -} limit = 300", "limit = 300"], (1, 2)),
                                 ("a.lua", ["--[[ note ]] limit = 300", "local s = [[", "limit = 300", "]]"], (1, 2, 3, 4)),
                                 ("a.rb", ["limit = 300", "=begin", "note", "=end", "limit = 300"], (1, 5))):
            for line in code:
                self.assertFalse(q.comment(rel, lines[line-1], lines, line), (rel, lines[line-1]))
        for rel, text in (("a.ps1", "# note"), ("a.ps1", "#> closes a comment seen without its file"), ("a.lua", "-- note"),
                          ("a.hs", "-- note"), ("a.rb", "# note")):
            self.assertTrue(q.comment(rel, text, [text], 1), (rel, text))

    def test_reveals_c580_one_receipt_without_an_answer_aborts_the_whole_check(self):
        for extra in ({"answer": None, "packet": "batch-0002.md", "ok": False},
                      {"packet": "batch-0002.md", "ok": False},
                      {"answer": "batch-0002.answer.md", "packet": None, "ok": True},
                      {"answer": "batch-0002.answer.md", "ok": "yes"}):
            self.receipts(self.good[0], extra)
            print("PROOF_REACHED", flush=True)
            result, code = q.check(self.args)
            self.assertEqual([r["status"] for r in result["results"]], ["quote_checked", "invalid"], extra)
            self.assertIn("malformed receipt", result["results"][1]["reason"])
            self.assertEqual(code, 1)

    def test_reveals_c580_a_summary_line_aborts_the_whole_check(self):
        for extra in ({"summary": {"launched": 2}}, ["note"], 7, {"answer": None, "packet": None}):
            self.receipts(*self.good, extra)
            print("PROOF_REACHED", flush=True)
            self.assertEqual(self.statuses(), ["quote_checked", "needs_context"], extra)

    def test_c580_a_malformed_receipt_is_a_failed_attempt_for_its_batch(self):
        self.receipts(*self.good, {"answer": None, "packet": "out/batch-0001.md", "ok": True})
        self.assertEqual(self.statuses(), ["invalid", "needs_context"])
        self.receipts(self.good[1], {"packet": "batch-0001.md"}, self.good[0])    # a later clean success counts
        self.assertEqual(self.statuses(), ["quote_checked", "needs_context"])


if __name__ == "__main__":
    unittest.main()
