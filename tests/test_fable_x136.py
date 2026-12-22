import unittest

import direct_run

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import lane


def test_x136_help_has_posix_example(capsys):
    with pytest.raises(SystemExit) as exc:
        lane.main(["--help"])
    assert exc.value.code == 0
    text = capsys.readouterr().out
    posix = [s.strip() for s in text.splitlines() if s.strip().startswith("python3 lane.py ")]
    assert posix, "the help has no example a Linux or macOS user can run as written"
    assert any(s.startswith("python3 lane.py open ") for s in posix)
    assert all("C:/" not in s for s in posix), "a POSIX example must not use a drive-letter path"
    assert 'python lane.py open "C:/work/project"' in text, "the Windows examples stay"


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
