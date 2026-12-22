import unittest

import direct_run

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import lane


def test_h117_form_feed_keeps_one_row(tmp_path):
    findings = tmp_path / "findings.tsv"
    body = "# a comment\r\ngnu.c\t120\tfoo\x0cbar\r\n\r\nx.py\t3\tone\u2028two\n"
    findings.write_bytes(body.encode("utf-8"))
    rows = lane.read_findings(findings)
    assert rows == [("gnu.c", 120, "foo\x0cbar"), ("x.py", 3, "one\u2028two")]


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
