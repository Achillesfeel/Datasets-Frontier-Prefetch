import unittest

import direct_run

import os
from pathlib import Path
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import count


def test_h074_hashes_table_is_compacted(tmp_path, monkeypatch):
    root, index = tmp_path / "tree", tmp_path / "index"
    root.mkdir()
    for name in ("a.txt", "b.txt"):
        (root / name).write_text("same words here", encoding="utf-8")
    a = SimpleNamespace(root=str(root), index=str(index), threads="1", seconds=0, meter=15)

    def lines():
        return (index / "hashes.tsv").read_text(encoding="utf-8").splitlines()

    count.build(a)
    assert len(lines()) == 2
    for round_no in (1, 2, 3):
        stamp = (1_600_000_000 + round_no * 1000) * 10**9
        for name in ("a.txt", "b.txt"):
            os.utime(root / name, ns=(stamp, stamp))
        count.build(a)
    # one current line per path, not one per re-hash
    assert len(lines()) == 2
    assert sorted(line.split("\t", 3)[3] for line in lines()) == ["a.txt", "b.txt"]
    # the kept hashes are still reused: a build with no file touched reads none again
    hashed = []
    monkeypatch.setattr(count, "file_hash", lambda path: hashed.append(path))
    count.build(a)
    monkeypatch.undo()
    assert hashed == []
    assert len(lines()) == 2
    (root / "b.txt").unlink()
    count.build(a)
    assert [line.split("\t", 3)[3] for line in lines()] == ["a.txt"]


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
