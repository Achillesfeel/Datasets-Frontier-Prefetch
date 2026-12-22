import unittest

import direct_run

from pathlib import Path
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import count


def test_h070_root_inside_secret_folder_is_not_opened(tmp_path, monkeypatch):
    monkeypatch.setattr(count.code_packet, "SECRET_FOLDERS", frozenset({"vaultdir"}))
    plain = tmp_path / "plain"
    secret_root = tmp_path / "VaultDir"
    below = secret_root / "sub"
    for folder in (plain, secret_root, below):
        folder.mkdir(parents=True)
        (folder / "one.txt").write_text("same words here", encoding="utf-8")
        (folder / "copy.txt").write_text("same words here", encoding="utf-8")

    # control: an ordinary root is still walked as non-secret
    assert [f[3] for f in count.walk(str(plain))] == [False, False]
    # ROOT is itself a secret folder, or lies below one
    assert all(f[3] for f in count.walk(str(secret_root)))
    assert all(f[3] for f in count.walk(str(below)))

    opened = []
    real_hash = count.file_hash

    def spy(path):
        opened.append(path)
        return real_hash(path)

    monkeypatch.setattr(count, "file_hash", spy)
    index = tmp_path / "index"
    count.build(SimpleNamespace(root=str(below), index=str(index), threads="1", seconds=0, meter=15))
    assert opened == []
    assert (index / "hashes.tsv").read_text(encoding="utf-8") == ""
    flags = [line.split("\t")[2] for line in (index / "files.tsv").read_text(encoding="utf-8").splitlines()]
    assert flags == ["1", "1"]


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
