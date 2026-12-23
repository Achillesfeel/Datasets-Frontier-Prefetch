import unittest

import direct_run

import os
from pathlib import Path
import stat
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import job_packet as job


def test_x134_job_folder_is_private(tmp_path, monkeypatch):
    base = tmp_path.resolve()
    root, files, out = base / "project", base / "files.json", base / "job"
    root.mkdir()
    (root / "one.py").write_bytes(b"a = 1\n")
    files.write_bytes(b'["one.py"]')
    # Windows stores no POSIX modes, so model them: mkdir under umask 022, chmod sets, rename carries.
    modes = {}
    real_mkdir, real_rename, real_chmod = Path.mkdir, Path.rename, os.chmod

    def mkdir(self, mode=0o777, parents=False, exist_ok=False):
        new = not self.exists()
        real_mkdir(self, mode, parents, exist_ok)
        if new:
            modes[self] = mode & ~0o022

    def chmod(path, mode, **kwargs):
        real_chmod(path, mode, **kwargs)
        if not isinstance(path, int):
            modes[Path(path)] = stat.S_IMODE(mode)

    def rename(self, target):
        result = real_rename(self, target)
        modes[Path(target)] = modes[self]
        return result

    monkeypatch.setattr(Path, "mkdir", mkdir)
    monkeypatch.setattr(os, "chmod", chmod)
    monkeypatch.setattr(Path, "rename", rename)
    job.build(root, files, out, 300_000)
    monkeypatch.undo()

    assert (out / "src" / "one.py").read_bytes() == b"a = 1\n"
    assert (out / "packet.md").is_file() and (out / "manifest.json").is_file()
    # No group or other access to the folder means no way to reach any file in it.
    assert oct(modes[out] & 0o077) == oct(0), f"job folder mode is {oct(modes[out])}"
    if os.name == "posix":
        assert stat.S_IMODE(out.stat().st_mode) & 0o077 == 0


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
