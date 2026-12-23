import unittest

import direct_run

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import packet


def test_x184_by_name_ignores_case_and_form(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    stored = "src/re\u0301sume\u0301.py"  # decomposed on disk

    def add(rel):
        (root / rel).parent.mkdir(exist_ok=True)
        (root / rel).write_text("x = 1\n", encoding="utf-8")

    for rel in ("src/Config.py", stored, "a/Tools.py", "b/tools.py", "c/README.md", "d/Readme.md",
                "c/MASSE.py", "c/VERSION", "c/STEP", "d/STEP"):
        add(rel)
    real_locate, real_walk, walks = packet.locate, packet.walk, []

    def strict(r, path):
        # As on ext4: only the exact spelling opens a file. On such a file system this changes nothing.
        return real_locate(r, path) if path in real_walk(r) else (None, "not found")

    def counted(r):
        walks.append(r)
        return real_walk(r)

    monkeypatch.setattr(packet, "locate", strict)
    monkeypatch.setattr(packet, "walk", counted)
    tree = real_walk(root)
    composed = "docs/r\u00e9sum\u00e9.py"
    sharp = "old/Ma\u00dfe.py"
    found = packet.gather(root, tree, [
        ("src/config.py:1", "src/config.py", 1),
        (composed, composed, None),
        ("old/tools.py", "old/tools.py", None),  # the exact spelling wins over a/Tools.py
        ("docs/readme.md", "docs/readme.md", None),
        (sharp, sharp, None)])
    assert list(found.wanted) == ["src/Config.py", stored, "b/tools.py"]
    assert found.by_name["src/Config.py"] == [(1, "src/config.py:1")]
    assert found.missing == {
        "docs/readme.md": "2 files have that name: `c/README.md`, `d/Readme.md`",
        sharp: "no file has that name under the root"}

    # Bare prose labels stay silent and cause no fresh listing, whether one or several files match loosely.
    found = packet.gather(root, tree, [("Version:2", "Version", 2), ("Step:2", "Step", 2)], refresh=True)
    assert (found.wanted, found.missing, found.skipped, walks) == ({}, {}, {}, [])

    # A file added after the batch listing is found by the comparison that follows the fresh one.
    add("late/New.py")
    found = packet.gather(root, tree, [("late/new.py", "late/new.py", None)], refresh=True)
    assert list(found.wanted) == ["late/New.py"]
    assert len(walks) == 1


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
