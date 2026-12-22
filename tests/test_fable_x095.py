import unittest

import direct_run

import json
import os
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import folder_packet as fp


def test_x095_own_packet_left_out_when_out_dir_case_differs(tmp_path, monkeypatch, capsys):
    root = tmp_path / "proj"
    (root / "packets").mkdir(parents=True)
    (root / "notes.md").write_text("hello notes\n", encoding="utf-8", newline="\n")
    typed = root / "Packets"                      # same directory, other letter case
    if not typed.is_dir():
        pytest.skip("needs a case-insensitive filesystem")
    argv = ["--out-dir", str(typed), str(root)]
    with monkeypatch.context() as m:
        # Linux and macOS: resolve() keeps the letter case that was typed instead of the case on disk.
        m.setattr(fp.Path, "resolve", lambda self, strict=False: Path(os.path.abspath(self)))
        assert fp.main(argv) == 0
        first = json.loads(capsys.readouterr().out)[0]
        assert fp.main(argv) == 0
        second = json.loads(capsys.readouterr().out)[0]
    assert first["files"] == 1
    assert second["files"] == 1, "the earlier packet was counted as folder content"
    assert second["text_files"] == 1
    text = (root / "packets" / "proj.md").read_text(encoding="utf-8")
    assert "### packets/proj.md" not in text


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
