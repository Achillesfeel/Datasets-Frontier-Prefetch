import unittest

import direct_run

import builtins
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import lane


def test_x148_named_pipe_is_not_opened(tmp_path, monkeypatch):
    """A named pipe inside ROOT must be refused before open(), which would block for ever waiting for a writer.
    Windows has no FIFOs, so one is simulated: a path that exists but is not a regular file (is_file() is False,
    as it is for a FIFO on Linux and macOS), and every open of it is counted instead of being left to hang."""
    root = tmp_path / "root"
    (root / "run").mkdir(parents=True)
    (root / "run" / "ctl").write_text("x\n", encoding="utf-8")
    (root / "run" / "real.txt").write_text("x\n", encoding="utf-8")

    real_is_file = Path.is_file

    def fake_is_file(self, *args, **kwargs):
        if self.name == "ctl":
            return False
        return real_is_file(self, *args, **kwargs)

    opened = []

    def fake_open(file, *args, **kwargs):
        if Path(file).name == "ctl":
            opened.append(str(file))
        return builtins.open(file, *args, **kwargs)

    monkeypatch.setattr(Path, "is_file", fake_is_file)
    monkeypatch.setattr(lane, "open", fake_open, raising=False)

    got, why = lane.disk_lines(str(root), "run/ctl", [1])
    assert opened == [], "disk_lines opened a path that is not a regular file; on a named pipe this blocks for ever"
    assert got is None
    assert why

    out = lane.confirm_on_disk(str(root), "run/ctl", 1, "x")
    assert out["confirmed"] is False
    assert opened == []

    got, why = lane.disk_lines(str(root), "run/real.txt", [1])
    assert why is None and got == {1: "x"}


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
