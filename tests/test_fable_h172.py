import unittest

import direct_run

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import save


def test_h172_shard_closed_during_load_is_not_deleted(tmp_path, monkeypatch):
    monkeypatch.setattr(save.atexit, "register", lambda f: f)
    journal = tmp_path / "files.jsonl"

    def manifest(shards):
        body = {"model": "m", "max_tokens": 8, "dim": 2, "shards": shards, "vectors": len(shards), "files": len(shards)}
        (tmp_path / "manifest.json").write_text(json.dumps(body), encoding="utf-8")

    def record(name, h):
        return json.dumps({"p": name, "s": 1, "m": 1, "c": [[1, 2, h]]}) + "\n"

    manifest([1])
    (tmp_path / "hashes-00001.txt").write_text("a\n", encoding="ascii")
    journal.write_text(record("a.py", "a"), encoding="utf-8")
    real_open, raced = open, []

    def racing_open(file, mode="r", *args, **kwargs):
        if Path(file) == journal and mode in ("r", "rb") and not raced:    # the journal is read as bytes now
            raced.append(True)
            # the other process closes shard 2 now: shard file, manifest, then the record
            (tmp_path / "hashes-00002.txt").write_text("b\n", encoding="ascii")
            manifest([1, 2])
            with real_open(journal, "a", encoding="utf-8") as fh:
                fh.write(record("b.py", "b"))
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(save, "open", racing_open, raising=False)
    saver = save.Saver(tmp_path, "m", 8)
    assert raced
    assert "b.py" in saver.done
    assert "deleted" not in journal.read_text(encoding="utf-8")


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
