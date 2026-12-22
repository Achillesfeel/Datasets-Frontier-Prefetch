import unittest

import direct_run

import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import packet


def test_h152_names_list_file_line(tmp_path, capsys):
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    brief = tmp_path / "brief.md"
    brief.write_text("Look at a.py:1\n", encoding="utf-8")
    good = {"root": str(tmp_path), "brief": str(brief)}
    for key, bad_line in (("span", 3), ("max_bytes", 2)):
        rows = [json.dumps(good)] * (bad_line - 1) + [json.dumps({**good, key: 0})]
        list_file = tmp_path / f"{key}.jsonl"
        list_file.write_text("\n".join(rows) + "\n", encoding="utf-8")
        with pytest.raises(SystemExit) as exc:
            packet.main(["--list-file", str(list_file)])
        assert exc.value.code == 2
        err = capsys.readouterr().err
        assert f"{key} must be 1 or greater." in err
        assert f"list file line {bad_line}" in err
    # A bad command-line value keeps its plain message.
    with pytest.raises(SystemExit) as exc:
        packet.main(["--root", str(tmp_path), "--brief", str(brief), "--span", "0"])
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "span must be 1 or greater." in err
    assert "list file line" not in err


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
