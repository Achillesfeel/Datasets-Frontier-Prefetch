"""X105: a folder argument that is a symlink loop gives one failed row, not a traceback."""

import unittest

import direct_run

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import folder_packet as fp  # noqa: E402


def test_x105_symlink_loop_is_one_failed_row(tmp_path, monkeypatch, capsys):
    good = tmp_path / "good"
    good.mkdir()
    (good / "a.md").write_text("hello\n", encoding="utf-8")
    real = Path.resolve

    def resolve(self, strict=False):
        # What Python 3.10-3.12 does for `ln -s loop loop`, even when not strict.
        if self.name == "loop":
            raise RuntimeError("Symlink loop from %r" % str(self))
        return real(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", resolve)

    # A looping folder argument: the good folder is still packed, the loop is one failed row.
    code = fp.main(["--out-dir", str(tmp_path / "out"), str(good), str(tmp_path / "loop")])
    rows = json.loads(capsys.readouterr().out)
    assert code == 1
    assert [r["ok"] for r in rows] == [True, False]
    assert rows[1]["error"] == "not a folder"
    assert (tmp_path / "out" / "good.md").is_file()

    # A looping --out-dir (the resolve in scan) must not raise either.
    code = fp.main(["--out-dir", str(tmp_path / "loop"), str(good)])
    rows = json.loads(capsys.readouterr().out)
    assert code in (0, 1) and len(rows) == 1


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
