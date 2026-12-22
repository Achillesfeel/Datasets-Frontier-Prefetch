import unittest

import direct_run

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import save


def test_h171_docstring_names_texts_file_and_memory():
    doc = save.__doc__
    layout = doc.split("Layout of an index folder:")[1]
    for name in save.shard_files(1):
        assert name in layout, f"{name} is written for every shard but missing from the documented layout"
    memory = doc.split("Each full shard")[0]
    assert "3 MB" in memory
    assert "text" in memory, "the memory sentence does not count the chunk texts held for the open shard"


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
