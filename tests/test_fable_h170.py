import unittest

import direct_run

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import reservation


def test_h170_read_only_file_is_not_a_reservation(tmp_path, monkeypatch):
    shard = tmp_path / "vectors-000.bin"
    shard.write_bytes(b"abc")
    held = reservation.Reservation(tmp_path)
    if os.name != "nt":
        # root may write to a 0444 file, so give the refusal an ordinary user gets
        def refuse(*args, **kwargs):
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(reservation, "open", refuse, raising=False)
    os.chmod(shard, 0o444)
    try:
        assert reservation.blocked(shard) is False, "a read-only file nobody holds was reported as reserved"
        if os.name == "nt":
            # real handles: a reservation must be seen on a read-only file and on a writable one
            held.hold(shard.name)
            assert shard.name in held.handles, held.notes
            assert reservation.blocked(shard) is True
            held.release()
            assert reservation.blocked(shard) is False

            os.chmod(shard, 0o666)
            held.hold(shard.name)
            assert shard.name in held.handles, held.notes
            assert reservation.blocked(shard) is True
            held.release()
            assert reservation.blocked(shard) is False

            held.open_append()
            assert held.append_handle is not None, held.notes
            assert reservation.blocked(tmp_path / "files.jsonl") is True
    finally:
        held.release()
        os.chmod(shard, 0o666)
    assert shard.read_bytes() == b"abc"
    assert reservation.blocked(tmp_path / "missing.bin") is False


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
