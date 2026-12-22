import unittest

import direct_run

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import folder_packet as fp


def test_h078_out_dir_typed_in_other_case(tmp_path, monkeypatch, capsys):
    root = tmp_path / "proj"
    (root / "packets").mkdir(parents=True)
    (root / "notes.md").write_text("hello\n", encoding="utf-8")
    out = root / "packets" / "proj.md"
    args = ["--out-dir", str(root / "packets"), str(root)]

    assert fp.main(args) == 0
    first = json.loads(capsys.readouterr().out)[0]
    assert first["files"] == 1
    first_text = out.read_text(encoding="utf-8")

    # Simulate a case-insensitive POSIX volume (macOS): resolve() keeps the letter case that
    # was typed, so its text differs from the on-disk name that os.walk yields.
    real = Path.resolve

    def typed_case(self, *a, **k):
        r = real(self, *a, **k)
        return r.with_name("Packets") if r.name == "packets" else r

    monkeypatch.setattr(fp.Path, "resolve", typed_case)

    assert fp.main(args) == 0
    second = json.loads(capsys.readouterr().out)[0]
    assert second["files"] == 1, "the earlier packet was counted as a file of the folder"
    assert second["text_files"] == first["text_files"]
    assert out.read_text(encoding="utf-8") == first_text


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
