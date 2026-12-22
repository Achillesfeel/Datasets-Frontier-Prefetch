import unittest

import direct_run

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import meaning_packet as mp


def test_h125_render_survives_surrogate_path():
    rel = "caf\udce9.py"                      # how Python gives a file name that is not valid UTF-8
    body = "\n".join(["value = 1"] * 5)
    out = mp.render([(rel, 1, 5, body)], 10_000)
    assert "### caf?.py lines 1-5" in out and "value = 1" in out
    out.encode("utf-8")
    # The first chunk does not fit whole, so the shortened cut is used; it must be writable too.
    small = mp.render([(rel, 1, 5, body)], len(mp.HEADING) + 70)
    assert "### caf?.py lines 1-2" in small
    small.encode("utf-8")


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
