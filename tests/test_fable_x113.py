import unittest

import direct_run

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import holder


def test_x113_backslash_name_copies(tmp_path):
    # A POSIX count index keys a file named notes\old.txt by that exact name. On Windows the same string
    # opens notes/old.txt, so the stat succeeds here too and only the lookup key is under test.
    name = "notes\\old.txt"
    f = tmp_path / name
    f.parent.mkdir(exist_ok=True)
    f.write_text("same", encoding="utf-8")
    (tmp_path / "b.txt").write_text("same", encoding="utf-8")
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "c.txt").write_text("same", encoding="utf-8")
    held = holder.Held.__new__(holder.Held)
    held.root = tmp_path
    held.copy_stamps = {}
    for rel in (name, "b.txt", "d/c.txt"):
        st = (tmp_path / rel).stat()
        held.copy_stamps[rel] = (st.st_size, st.st_mtime_ns)
    group = [name, "b.txt", "d/c.txt"]
    held.copies = {rel: group for rel in group}

    out = held.copies_of(name)
    assert out["path"] == name
    assert out["identical_files"] == 2
    assert sorted(out["shown"]) == ["b.txt", "d/c.txt"]

    # a path typed with Windows separators is still translated when it is not a name in the count
    out = held.copies_of("d\\c.txt")
    assert out["path"] == "d/c.txt"
    assert out["identical_files"] == 2


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
