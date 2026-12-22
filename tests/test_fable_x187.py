import unittest

import direct_run

import os
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import packet


def test_x187_read_only_packet_refused_as_root(tmp_path, monkeypatch):
    out = tmp_path / "PREFETCH.md"
    out.write_bytes(b"old packet\n")
    real_stat = Path.stat

    def fake_stat(self, *args, **kwargs):
        # Simulate root on POSIX: the mode bits say read-only, yet the file still opens for writing.
        st = real_stat(self, *args, **kwargs)
        if self.name == "PREFETCH.md":
            return os.stat_result((st.st_mode & ~0o222,) + tuple(st)[1:])
        return st

    monkeypatch.setattr(packet, "on_windows", lambda: False)
    monkeypatch.setattr(packet.Path, "stat", fake_stat)
    with pytest.raises(PermissionError):
        packet.write_packet(out, b"new packet\n")
    assert out.read_bytes() == b"old packet\n"
    assert [p.name for p in tmp_path.iterdir()] == ["PREFETCH.md"]


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
