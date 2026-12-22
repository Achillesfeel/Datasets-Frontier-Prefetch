import unittest

import direct_run

import json
from pathlib import Path
import sys
import unicodedata

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import packet

NAME = "cafe\u0301.py"  # decomposed: e + U+0301, as ls, find and Finder give it


def test_x179_decomposed_names(tmp_path, capsys):
    assert packet.mentions(f"Fix {NAME} please") == [(NAME, NAME, None)]
    nested = "src/cafe\u0301/main.py"
    assert packet.mentions(f"see {nested}:3 first") == [(f"{nested}:3", nested, 3)]
    # Plain names are unchanged.
    assert packet.mentions("see src/app.py:7.") == [("src/app.py:7", "src/app.py", 7)]

    root = tmp_path / "root"
    root.mkdir()
    (root / NAME).write_text("x = 1\n", encoding="utf-8")
    brief = tmp_path / "brief.md"
    brief.write_text(f"Fix {NAME}\n", encoding="utf-8")
    code = packet.main(["--root", str(root), "--brief", str(brief)])
    rows = json.loads(capsys.readouterr().out)
    assert rows[0]["error"] == ""
    assert code == 0 and rows[0]["ok"] is True
    assert [unicodedata.normalize("NFC", f) for f in rows[0]["files"]] == ["caf\u00e9.py"]


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
