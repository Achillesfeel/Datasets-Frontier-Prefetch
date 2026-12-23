"""X108: ask must answer when an indexed file has a name that is not valid UTF-8.

POSIX gives such a name to Python as a str with a lone surrogate. The name is made here by the same decoding and
loaded from files.jsonl, so no such file has to exist on disk and the test means the same on Windows.
"""

import unittest

import direct_run

import json
import sys
import threading
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import holder


def test_x108_ask_answers_with_a_non_utf8_file_name(tmp_path):
    bad = b"caf\xe9.py".decode("utf-8", "surrogateescape")    # what os.fsdecode gives on Linux
    records = [{"p": bad, "s": 24, "m": 1, "c": [[1, 2, "h1"]]},
               {"p": "ok.py", "s": 23, "m": 1, "c": [[1, 2, "h2"]]}]
    (tmp_path / "files.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")

    held = holder.Held.__new__(holder.Held)                    # no model and no card
    held.dir, held.lock = tmp_path, threading.RLock()
    held.files, held.where, held.small = {}, {}, {}
    held.terms = holder.mp.TermCounts(holder.TERM_CHARS)
    held.hashes = ["h1", "h2"]
    held.texts = [f"{bad}\ndef bad():\n    return 1", "ok.py\ndef ok():\n    return 2"]
    held.vec = np.eye(2, 4, dtype=np.float32)
    held.embed = lambda texts: np.ones((len(texts), 4), dtype=np.float32)
    held._load_files()

    out = held.ask("what does bad return", 24000)              # raised UnicodeEncodeError

    assert out["chunks_shown"] == 2
    assert "### caf\\udce9.py lines 1-2\n" in out["packet"]
    assert "def bad():" in out["packet"]
    assert "### ok.py lines 1-2\n" in out["packet"]
    out["packet"].encode("utf-8")
    assert set(held.files) == {bad, "ok.py"}                   # the file stays indexed under its real name


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
