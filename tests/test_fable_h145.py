import unittest

import direct_run

import errno
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import packet


def test_h145_name_too_long_is_not_found(tmp_path, monkeypatch, capsys):
    # A real over-long name on POSIX; a stand-in on Windows, where the error is simulated only.
    name = ("a" * 300 if os.name != "nt" else "toolong") + ".json"
    root = tmp_path / "repo"
    root.mkdir()
    (root / "app.py").write_text("one\ntwo\nthree\n", encoding="utf-8")
    brief = tmp_path / "brief.md"
    brief.write_text(f"Fix app.py:2 and read data/{name} first.\n", encoding="utf-8")
    real = Path.is_file

    def is_file(self, *args, **kwargs):
        # What Path.is_file does before Python 3.14 for a name the file system refuses.
        if self.name == name:
            raise OSError(errno.ENAMETOOLONG, "File name too long")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "is_file", is_file)
    code = packet.main(["--root", str(root), "--brief", str(brief)])
    row = json.loads(capsys.readouterr().out)[0]
    assert row["error"] == ""
    assert row["ok"] is True and code == 0
    assert row["files"] == ["app.py"]
    text = (tmp_path / "PREFETCH.md").read_text(encoding="utf-8")
    assert "## Not found" in text
    assert name in text


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
