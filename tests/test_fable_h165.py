import unittest

import direct_run

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import questions as q


def flagged(lines):
    return [n for n in range(1, len(lines) + 1) if q.in_docstring(lines, n)]


def test_h165_docstring_in_unparsable_file():
    def source(show):
        return [
            'def limit():',
            '    u"""Returns the retry limit.',
            '    An escaped \\""" stays inside.',
            '    Interior prose.',
            '    """',
            '    ' + show,
            '    cursor.execute(',
            '        """',
            '        DELETE FROM accounts',
            '        """, (token,))',
            "    text = '''",
            '    value = 3',
            "    '''",
            '    return 3',
        ]

    # The parsed path sets the expected result; the Python 2 print makes ast.parse fail.
    assert flagged(source('print("x")')) == [2, 3, 4, 5]
    old = source('print "x"')
    assert flagged(old) == [2, 3, 4, 5]
    assert q.comment("a.py", old[1], old, 2) is True
    assert q.comment("a.py", old[3], old, 4) is True
    for n in (6, 7, 9, 12, 14):
        assert q.comment("a.py", old[n-1], old, n) is False

    # A bracket left open earlier does not hide a later docstring.
    assert flagged(["call(", "def f():", "    r'''Deletes the account.", "    Interior.", "    '''", "    return 1"]) == [3, 4, 5]
    # A string that is only part of an expression is code.
    assert flagged(['print "x"', "'''", "Hello %s", "''' % name"]) == []
    # With a triple quote left open, nothing is guessed.
    assert flagged(["def f():", "    '''", "    Prose.", "    '''", "    return 1", "x = '''"]) == []


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
