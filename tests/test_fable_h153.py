import unittest

import direct_run

import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import packet


def test_h153_list_file_help_matches_behaviour(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.delenv("FORCE_COLOR", raising=False)

    # Behaviour (unchanged): --out cannot be combined with --list-file.
    list_file = tmp_path / "items.jsonl"
    (tmp_path / "brief.md").write_text("brief\n", encoding="utf-8")
    # One good line: an empty list file exits 2 as well, so only the message tells the refusal apart.
    list_file.write_text(json.dumps({"root": str(tmp_path), "brief": str(tmp_path / "brief.md")}) + "\n", encoding="utf-8")
    with pytest.raises(SystemExit) as stopped:
        packet.main(["--list-file", str(list_file), "--out", str(tmp_path / "P.md")])
    assert stopped.value.code == 2
    refusal = capsys.readouterr().err
    assert "--list-file cannot be combined with" in refusal and "--out" in refusal
    assert not (tmp_path / "P.md").exists()

    # The help must say the same thing, not that every option above fills in a line.
    with pytest.raises(SystemExit) as stopped:
        packet.main(["--help"])
    assert stopped.value.code == 0
    shown = re.sub(r"\s+", "", capsys.readouterr().out)
    assert "Theoptionsabovefillinwhatalineleavesout" not in shown
    assert "--command,--span,--max-bytesand--testsfillinwhatalineleavesout" in shown
    assert "--root,--briefand--outcannotbecombinedwith--list-file" in shown


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
