import unittest

import direct_run

import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import job_packet as job


def test_x130_reserved_name_message_says_why(tmp_path):
    files = tmp_path.resolve() / "files.json"
    files.write_bytes(json.dumps(["one.py", "drivers/i2c/aux.c"]).encode())
    # Still rejected on every OS, but the message must name the cause.
    with pytest.raises(ValueError) as caught:
        job.file_list(files)
    message = str(caught.value)
    assert message.startswith("invalid relative path at entry 2 in --files")
    assert "Windows reserved" in message
    # Other invalid entries keep the plain message.
    files.write_bytes(json.dumps(["bad./one.py"]).encode())
    with pytest.raises(ValueError) as caught:
        job.file_list(files)
    assert str(caught.value) == "invalid relative path at entry 1 in --files"
    assert job.reserved_part("nul") and not job.reserved_part("one.py")


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
