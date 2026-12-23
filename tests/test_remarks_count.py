import unittest

import direct_run

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import count  # noqa: E402


def test_help_separates_exact_seconds_from_delayed_stop():
    text = " ".join(count.__doc__.split())
    assert "--seconds stops the hashing, tuning included, before the next file is opened." in text
    assert "A file named STOP in INDEX does the same within about half a second" in text
    assert "--seconds and a file named STOP" not in text


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
