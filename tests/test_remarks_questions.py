import unittest

import direct_run

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import questions


def crlf(*lines):
    return [line + "\r" for line in lines]


def test_continued_string_is_code_in_crlf_file():
    lines = crlf("x = \\", "    'abc'")
    assert questions.in_docstring(lines, 2) is False
    assert questions.comment("app.py", "'abc'", lines, 2) is False


def test_continued_string_is_code_in_crlf_file_that_does_not_parse():
    lines = crlf("print 'old syntax'", "x = \\", "    'abc'")
    assert questions.in_docstring(lines, 3) is False


def test_docstring_is_still_found_in_crlf_file_with_continuation():
    lines = crlf("def f():", "    '''First line", "    second line'''", "    x = \\", "        'abc'", "    return x")
    assert questions.in_docstring(lines, 2) is True
    assert questions.in_docstring(lines, 3) is True
    assert questions.in_docstring(lines, 5) is False
    assert questions.in_docstring(lines, 6) is False


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
