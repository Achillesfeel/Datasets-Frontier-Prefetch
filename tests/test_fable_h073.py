import unittest

import direct_run

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import count  # noqa: E402


def test_h073_torn_hash_line_is_ignored(tmp_path, monkeypatch, capsys):
    def run(*argv):
        monkeypatch.setattr(sys, "argv", ["count.py", *argv])
        count.main()
        return capsys.readouterr().out

    root, index = tmp_path / "tree", tmp_path / "index"
    for rel in ("a/one.txt", "b/copy.txt"):
        (root / rel).parent.mkdir(parents=True)
        (root / rel).write_text("same words here", encoding="utf-8")
    run("build", str(root), str(index), "--threads", "1")
    hp = index / "hashes.tsv"
    lines = hp.read_bytes().splitlines(keepends=True)
    assert len(lines) == 2
    # A killed build: the second record is lost and the file ends inside an escaped path, mid UTF-8 character.
    hp.write_bytes(lines[0] + b'7\t1\tabc\t./"dir/na\xc3')

    # Before the fix this report exits 2 on the torn tail.
    assert "still to hash: 1" in run("report", str(index))
    # The next build must not join its first record to the torn tail.
    assert "pending hashes: 0" in run("build", str(root), str(index), "--threads", "1")
    out = run("report", str(index))
    assert "still to hash: 0" in out
    assert "extra copies: 1 files" in out
    assert sorted(count.read_hashes(hp)) == ["a/one.txt", "b/copy.txt"]


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
