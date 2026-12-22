import unittest

import direct_run

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import packet


def test_h154_deeply_nested_list_line_is_usage_error(tmp_path, capsys):
    list_file = tmp_path / "items.jsonl"
    list_file.write_text("[" * 100_000 + "\n", encoding="utf-8")
    with pytest.raises(SystemExit) as caught:
        packet.main(["--list-file", str(list_file)])
    assert caught.value.code == 2
    assert "list file line 1 is not JSON" in capsys.readouterr().err


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
