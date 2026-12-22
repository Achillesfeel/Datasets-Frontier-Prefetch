import unittest

import direct_run

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import meaning_packet as mp


def test_h134_failed_main_replace_restores_wide_packet(tmp_path, monkeypatch):
    first = tmp_path / "PACKETS" / "a.md"
    wide = first.parent / "wide" / "a.md"
    chunks = [("app/gate.py", 1, 2, "def allow(word):\n    return True")]
    mp.write_packets(first, "the old report", chunks, 1, 2000, 4000)
    old_main, old_wide = first.read_bytes(), wide.read_bytes()
    assert b"the old report" in old_wide

    real = mp.replace_file

    def locked(tmp, path):
        if Path(path) == first:
            raise PermissionError("held open by another program")
        real(tmp, path)

    monkeypatch.setattr(mp, "replace_file", locked)
    with pytest.raises(PermissionError):
        mp.write_packets(first, "the new report", chunks, 1, 2000, 4000)

    assert first.read_bytes() == old_main
    # the failed row must not leave a new wide packet beside the old main packet
    assert wide.read_bytes() == old_wide
    assert not list(first.parent.rglob("*.tmp"))


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
