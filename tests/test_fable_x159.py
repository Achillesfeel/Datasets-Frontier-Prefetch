import unittest

import direct_run

import sys
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import meaning_packet as mp


def test_x159_decomposed_path_matches_composed_report():
    composed = "r\u00e9sum\u00e9_parser.py"
    # What a macOS directory listing returns for this name: each e followed by U+0301.
    listed = unicodedata.normalize("NFD", composed)
    assert listed != composed
    typed = "the r\u00e9sum\u00e9 reader drops a field"
    docs = [
        mp.as_doc(("app/other.py", 1, 2, "def other():\n    return 1")),
        mp.as_doc((f"app/{listed}", 1, 2, "def load(path):\n    return open(path)")),
    ]
    assert "r\u00e9sum\u00e9" in mp.words(docs[1])
    assert "sume" not in mp.words(docs[1])
    for tokens in (mp.words, mp.code_words):
        assert mp.Keywords(docs, tokens=tokens).order(typed, matched=True) == [1]


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
