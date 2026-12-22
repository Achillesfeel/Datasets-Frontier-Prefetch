import unittest

import direct_run

import json
import os
from pathlib import Path, PurePosixPath
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import lane


class Reached(Exception):
    """open_lane got past the root check."""


def test_x143_reopen_same_root_other_case(tmp_path, monkeypatch, capsys):
    root = tmp_path / "proj"
    root.mkdir()
    other = tmp_path / "PROJ"                      # the same folder on a volume that ignores case
    if not other.is_dir():
        pytest.skip("this volume tells letter case apart, so PROJ is another folder")
    lane_dir = tmp_path / "lane"
    lane_dir.mkdir()
    (lane_dir / "LANE.json").write_text(json.dumps({"root": str(root), "state": "closed"}), encoding="utf-8")

    def resolve(self, strict=False):
        # macOS: resolve() keeps the case as typed, and paths compare case-sensitively
        return PurePosixPath(Path(os.path.abspath(self)).as_posix())

    def stop(*args):
        raise Reached

    with monkeypatch.context() as m:
        m.setattr(Path, "resolve", resolve)
        m.setattr(lane, "lane_prefix", stop)       # the first step after the root check
        try:
            code = lane.open_lane(None, other, lane_dir)
        except Reached:
            code = None
    out = capsys.readouterr().out
    assert code is None, f"reopen of the same folder was refused with exit {code}: {out}"


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
