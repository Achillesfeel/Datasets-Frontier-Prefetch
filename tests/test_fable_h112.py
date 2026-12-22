import unittest

import direct_run

import os
from pathlib import Path
import sys
import unicodedata

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import lane


def test_h112_lane_inside_root_typed_another_way(tmp_path, monkeypatch):
    def fold(p):
        return unicodedata.normalize("NFC", os.fspath(p)).casefold()

    # Stand-in for a volume that ignores case (and accent form), as the default macOS one does: two spellings, one folder.
    monkeypatch.setattr(lane.os.path, "samefile", lambda a, b: fold(a) == fold(b))
    root = tmp_path / "caf\u00e9"
    (root / "lane").mkdir(parents=True)
    # pathlib on Windows folds case itself, so the second spelling is the one that shows the fault there.
    for typed in ("Caf\u00e9", "cafe\u0301"):
        prefix = lane.lane_prefix(root, tmp_path / typed / "lane")
        assert prefix == "lane", f"{typed!r}: a lane inside ROOT was taken as outside it"
        assert lane.in_lane("lane/LANE.json", prefix)


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
