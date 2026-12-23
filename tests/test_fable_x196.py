import unittest

import direct_run

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))

import prefetch


def test_x196_missing_gh_error_names_the_searched_path(tmp_path, monkeypatch, capsys):
    """gh is installed, but the inherited PATH lacks its folder, as under the Dock, launchd or cron."""
    searched = tmp_path / "searched"
    installed = tmp_path / "installed"
    searched.mkdir()
    installed.mkdir()
    for name in ("gh", "gh.exe"):
        (installed / name).write_text("")
        (installed / name).chmod(0o755)
    assert prefetch.find_gh({"PATH": str(installed)})  # gh is usable once its folder is on PATH

    monkeypatch.setenv("PATH", str(searched))
    with pytest.raises(SystemExit) as stop:
        prefetch.main(["user"])

    captured = capsys.readouterr()
    assert stop.value.code == 2
    assert captured.out == ""
    assert "GitHub CLI (gh) is unavailable in this task" in captured.err
    assert f"PATH={searched}" in captured.err, "the error does not say which PATH was searched"


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
