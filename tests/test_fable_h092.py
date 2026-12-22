"""A path with an embedded NUL must be refused by the holder like any other path it may not read.

resolve() or stat() raises ValueError for such a path, which is not an OSError, so readable() raised
instead of returning False, and confirm() and may_remain() raised with it.
"""

import unittest

import direct_run

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import holder


def test_h092_nul_in_path_is_refused(tmp_path):
    root = tmp_path.resolve()
    (root / "a.py").write_text("x = 1\n", encoding="utf-8")
    held = holder.Held.__new__(holder.Held)            # no index, model or card: only the path checks are used
    held.root, held.files = root, {}
    bad = "a\x00.py"

    assert held.readable("a.py") is True               # an ordinary file is still read
    assert held.readable(bad) is False                 # raised ValueError before the fix
    assert held.spelled(bad) == bad
    out = held.confirm(bad, 1, "x = 1")
    assert out["confirmed"] is False and out["found"] is False
    assert held.may_remain(bad) is False               # no disk holds such a name, so a refresh may drop it


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
