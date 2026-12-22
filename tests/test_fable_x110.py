"""A looping symlink (ln -s loop.py loop.py) makes Path.resolve() raise RuntimeError on Python 3.12 and earlier.

readable() must answer False for it, so lines, confirm and may_remain give the normal refusal instead of raising.
The loop is simulated by patching Path.resolve, so the test shows the fault on Windows and on Python 3.13 too.
"""

import unittest

import direct_run

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import holder  # noqa: E402


def test_x110_symlink_loop_is_refused(tmp_path, monkeypatch):
    held = holder.Held.__new__(holder.Held)                # no index, no model: only what readable() uses
    held.root, held.files = tmp_path, {}
    real = Path.resolve

    def resolve(self, strict=False):
        if self.name == "loop.py":
            raise RuntimeError(f"Symlink loop from {str(self)!r}")
        return real(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", resolve)
    assert held.readable("loop.py") is False
    assert held.may_remain("loop.py") is False             # not on disk here, so known to be missing
    assert held.current("loop.py") == (False, "not an indexed text file, and not one the holder may read")
    out = held.confirm("loop.py", 1, "x")
    assert out["confirmed"] is False and out["found"] is False


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
