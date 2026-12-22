try:
    import numpy  # noqa: F401  loaded before any patch of sys.modules: dropped from there, it cannot load twice in one process
except ImportError:
    numpy = None
import unittest

import direct_run

import json
import sys
import tracemalloc
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import save


def test_f229_journal_is_streamed_on_open(tmp_path):
    """Many edits of one file: opening must not hold the whole journal in memory."""
    chunks = [[i, i + 1, f"{i:040x}"] for i in range(20)]
    line = json.dumps({"p": "a.py", "s": 1, "m": 1, "c": chunks}) + "\n"
    kept = json.dumps({"p": "b.py", "s": 2, "m": 3, "c": []}) + "\n"
    journal = tmp_path / "files.jsonl"
    journal.write_text(line * 2000 + kept + '{"p":"cut', encoding="utf-8")
    size = journal.stat().st_size

    tracemalloc.start()
    try:
        saver = save.Saver(tmp_path, "model", 512)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    saver.close()

    # The result is unchanged: a.py has no chunks on disk, and its removal follows the ended cut-off line.
    assert saver.done == {"b.py": (2, 3)}
    lines = journal.read_text(encoding="utf-8").splitlines()
    assert lines[-2] == '{"p":"cut'
    assert json.loads(lines[-1]) == {"p": "a.py", "deleted": True}

    # An empty journal opens too, and stays empty.
    empty = tmp_path / "empty"
    empty.mkdir()
    (empty / "files.jsonl").write_text("", encoding="utf-8")
    other = save.Saver(empty, "model", 512)
    other.close()
    assert other.done == {}
    assert (empty / "files.jsonl").read_bytes() == b""

    assert peak < size / 2, f"opening held {peak} bytes for a journal of {size} bytes"


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
