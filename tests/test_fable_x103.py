"""X103: a permission error while checking the folder or the output file must be a failed row, not a traceback."""

import unittest

import direct_run

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import folder_packet as fp  # noqa: E402


def denied(path):
    return PermissionError(13, "Permission denied", str(path))


def test_x103_permission_error_is_failed_row(tmp_path, monkeypatch, capsys):
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "a.md").write_text("hello\n", encoding="utf-8")
    out_dir = tmp_path / "packets"
    out_dir.mkdir()
    existing = out_dir / "proj.md"
    existing.write_text("root-owned, mode 0600\n", encoding="utf-8")

    # 1. The existing output file cannot be read (POSIX: owned by root, mode 0600).
    def unreadable(path, marker):
        raise denied(path)

    with monkeypatch.context() as m:
        m.setattr(fp.packet, "is_packet", unreadable)
        code = fp.main(["--out-dir", str(out_dir), str(proj)])
    rows = json.loads(capsys.readouterr().out)
    assert code == 1
    assert rows[0]["ok"] is False and "Permission denied" in rows[0]["error"]
    assert existing.read_text(encoding="utf-8") == "root-owned, mode 0600\n"

    # 2. Python 3.10-3.12 on POSIX: Path.exists() and Path.is_dir() re-raise EACCES under a chmod 000 parent.
    real_exists, real_is_dir = Path.exists, Path.is_dir

    def exists(self, *args, **kwargs):
        if self.name == "proj.md":
            raise denied(self)
        return real_exists(self, *args, **kwargs)

    def is_dir(self, *args, **kwargs):
        if self.name == "locked":
            raise denied(self)
        return real_is_dir(self, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(Path, "exists", exists)
        m.setattr(Path, "is_dir", is_dir)
        code = fp.main(["--out-dir", str(out_dir), str(tmp_path / "locked"), str(proj)])
    rows = json.loads(capsys.readouterr().out)
    assert code == 1
    assert [r["ok"] for r in rows] == [False, False]
    assert all("Permission denied" in r["error"] for r in rows)


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
