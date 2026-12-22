import unittest

import direct_run

import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import job_packet as job


def test_x132_unicode_forms_are_duplicates(tmp_path):
    files = tmp_path / "files.json"
    composed, decomposed = "caf\u00e9.py", "cafe\u0301.py"
    assert composed != decomposed
    # Distinct names are still accepted.
    files.write_bytes(json.dumps([composed, "cafe.py"]).encode())
    assert job.file_list(files) == [composed, "cafe.py"]
    # The same name in two Unicode forms is one file on APFS: refuse it up front.
    files.write_bytes(json.dumps([composed, decomposed]).encode())
    with pytest.raises(ValueError, match="duplicate path"):
        job.file_list(files)


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
