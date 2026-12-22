"""X097: an earlier packet is left out even when --out-dir is typed in another case than the stored name."""

import unittest

import direct_run

import json
import os
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import folder_packet


def test_x097_out_dir_typed_in_other_case(tmp_path, monkeypatch, capsys):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "notes.md").write_text("hello\n", encoding="utf-8", newline="\n")

    assert folder_packet.main(["--out-dir", str(root / "packets"), str(root)]) == 0
    first = json.loads(capsys.readouterr().out)[0]
    assert first["files"] == 1
    if not (root / "Packets" / "proj.md").exists():
        pytest.skip("needs a file system that ignores case, as on macOS and Windows")

    # On macOS Path.resolve() follows links but keeps the case the user typed. On Windows it returns
    # the stored case, which hides the fault, so give it the POSIX behaviour here.
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False: Path(os.path.abspath(self)))

    assert folder_packet.main(["--out-dir", str(root / "Packets"), str(root)]) == 0
    second = json.loads(capsys.readouterr().out)[0]
    monkeypatch.undo()

    text = (root / "packets" / "proj.md").read_text(encoding="utf-8")
    assert second["files"] == first["files"], "the earlier packet was counted as a file of the folder"
    assert second["text_files"] == first["text_files"]
    assert "proj.md (" not in text, "the earlier packet was quoted in the new packet"


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
