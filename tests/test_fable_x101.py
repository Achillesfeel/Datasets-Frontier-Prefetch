"""X101: a file or folder name with a line break must not forge a heading or a line in the folder packet."""

import unittest

import direct_run

from collections import Counter
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import folder_packet


def test_x101_names_stay_on_one_line(monkeypatch):
    # POSIX names may hold line breaks; Windows cannot create them, so what the walk would return is simulated.
    breaks = "\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"      # every character splitlines() breaks on
    escapes = r"\n \r \x0b \x0c \x1c \x1d \x1e \x85 \u2028 \u2029".split()
    evil = "x" + "".join(b + "### f" for b in breaks)
    shown = "x" + "".join(e + "### f" for e in escapes)

    def fake_scan(root, *, out=None, unseen=None):
        unseen.append(evil)
        texts = [(evil + ".md", 10), (r"a\nb.md", 10)]
        return texts, Counter({evil: 2}), Counter({evil: 20}), Counter({"." + evil: 2}), 0

    monkeypatch.setattr(folder_packet, "scan", fake_scan)
    monkeypatch.setattr(folder_packet, "head_of", lambda path, head, *, details=False: ("real body", False, 10, True))
    text, facts = folder_packet.build(Path(evil), 300_000, 2_500)
    lines = text.splitlines()
    assert facts["shown"] == 2
    assert [line for line in lines if line.startswith("### f")] == []
    # The five places a name reaches the packet: folder, unseen list, tree row, file types, section heading.
    assert "Folder: " + shown in lines
    assert f"Could not be listed or measured, so missing from the tree, file counts and contents below, but counted as unreadable in the last line: 1 ({shown})." in lines
    assert f"- {shown}: 2 files, 0.0 MB" in lines
    assert f".{shown} 2" in lines
    # A literal backslash is doubled, so it cannot be mistaken for an escaped line break.
    headings = [line for line in lines if line.startswith("### ")]
    assert headings == [r"### a\\nb.md (10 bytes, whole)", f"### {shown}.md (10 bytes, whole)"]


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
