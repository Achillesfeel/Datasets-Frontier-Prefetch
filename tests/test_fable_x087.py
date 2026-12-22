import unittest

import direct_run

import builtins
import os
from pathlib import Path
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import count


def test_x087_dataless_file_is_not_opened(tmp_path, monkeypatch):
    evicted = tmp_path / "evicted.mov"
    local = tmp_path / "local.mov"
    evicted.write_bytes(b"same size body")
    local.write_bytes(b"same size body")

    real_lstat = os.lstat

    def fake_lstat(path, *args, **kwargs):
        st = real_lstat(path, *args, **kwargs)
        if os.path.basename(os.fspath(path)) == "evicted.mov":
            # What macOS reports for a file evicted by Optimize Mac Storage (SF_DATALESS).
            return SimpleNamespace(st_flags=0x40000000, st_mode=st.st_mode, st_size=st.st_size, st_mtime_ns=st.st_mtime_ns)
        return st

    opened = []

    def spy_open(path, *args, **kwargs):
        opened.append(os.path.basename(os.fspath(path)))
        return builtins.open(path, *args, **kwargs)

    monkeypatch.setattr(count.os, "lstat", fake_lstat)
    monkeypatch.setattr(count, "open", spy_open, raising=False)

    assert count.file_hash(str(evicted)) is None, "a dataless file must not be hashed"
    assert "evicted.mov" not in opened, "a dataless file must not be opened (opening downloads it)"

    digest = count.file_hash(str(local))
    assert digest and len(digest) == 32, "a downloaded file is still hashed"
    assert opened == ["local.mov"]


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
