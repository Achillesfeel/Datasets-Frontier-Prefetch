"""A second process must not write an index folder that another process is writing."""

import unittest

import direct_run

import atexit
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import numpy as np
import save

CHILD = """
import sys
sys.path.insert(0, sys.argv[1])
import numpy as np
import save
s = save.Saver(sys.argv[2], "model", 8)
s.add(["bbbb"], np.ones((1, 4), dtype=np.float32), ["second"])
s.close()
"""


def second_writer(folder):
    return subprocess.run([sys.executable, "-c", CHILD, str(SCRIPTS), str(folder)],
                          capture_output=True, text=True, timeout=120)


def test_f231_second_writer_is_refused(tmp_path):
    folder = tmp_path / "index"
    first = save.Saver(folder, "model", 8)
    atexit.unregister(first.close)
    try:
        first.add(["aaaa"], np.zeros((1, 4), dtype=np.float32), ["first"])
        run = second_writer(folder)
        assert run.returncode != 0, "a second process wrote the folder while the first still had it open"
        assert "another process" in run.stderr
        assert not (folder / "manifest.json").exists()
        assert not list(folder.glob("hashes-*"))
    finally:
        first.close()
    assert (folder / "hashes-00001.txt").read_text(encoding="ascii").split() == ["aaaa"]
    assert json.loads((folder / "manifest.json").read_text(encoding="utf-8"))["shards"] == [1]
    run = second_writer(folder)                      # the first writer has closed: the folder is free again
    assert run.returncode == 0, run.stderr
    assert json.loads((folder / "manifest.json").read_text(encoding="utf-8"))["shards"] == [1, 2]
    assert (folder / "hashes-00002.txt").read_text(encoding="ascii").split() == ["bbbb"]


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
