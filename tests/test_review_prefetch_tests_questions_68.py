"""Review slice prefetch-tests-questions-68: the one rule a test of another name was pinning without saying so."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_questions


class RepeatedSuccess(test_questions.Questions):
    """Only setUp is taken from test_questions: its own tests are not run a second time here."""

    def test_two_successes_for_one_answer_are_refused_as_repeated(self):
        """One answer file with two ok receipts: which launch wrote it cannot be told, so no quote is confirmed."""
        receipt = json.dumps({"answer": self.answer.name, "ok": True})
        (self.answer.parent/"results.jsonl").write_text(receipt + "\n" + receipt)
        result, code = test_questions.q.check(self.args)
        self.assertEqual(code, 1)
        self.assertEqual([r["status"] for r in result["results"]], ["invalid", "invalid"])
        self.assertIn("repeated success", result["results"][0]["reason"])
        self.assertEqual(result["counts"]["quote_checked"], 0)


for name in [n for n in vars(test_questions.Questions) if n.startswith("test_")]:
    setattr(RepeatedSuccess, name, None)             # None: unittest does not collect it, nor does pytest


if __name__ == "__main__":
    unittest.main()
