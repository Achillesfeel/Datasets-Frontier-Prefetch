"""Offline tests for save.py: cut-off journal lines, lone surrogates, power cuts and failed appends."""
import atexit
import json
import os
import sys
import unittest
from pathlib import Path

import pytest

import direct_run

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
try:
    import numpy as np
    import save
except ModuleNotFoundError as exc:
    if exc.name != "numpy":
        raise
    save = None

pytestmark = pytest.mark.skipif(save is None, reason="save needs numpy")


def test_f230_cut_off_line_does_not_swallow_next_record(tmp_path):
    first = save.Saver(tmp_path, "model", 512)
    first.add_file({"p": "a.py", "s": 1, "m": 1, "c": []})
    first.close()
    with open(tmp_path / "files.jsonl", "a", encoding="utf-8") as fh:
        fh.write('{"p":"b.py","s":1')        # a kill in the middle of an append

    second = save.Saver(tmp_path, "model", 512)
    assert set(second.done) == {"a.py"}         # no record lost its chunks
    second.remove_files(["a.py"])
    second.close()

    third = save.Saver(tmp_path, "model", 512)
    third.close()
    assert third.done == {}                     # the removal survived the restart


def test_f232_lone_surrogate_is_saved(tmp_path, monkeypatch):
    """A chunk whose text holds a lone surrogate must not stop the index from being saved."""
    monkeypatch.setattr(save, "SHARD_ROWS", 2)
    monkeypatch.setattr(save.atexit, "register", lambda *a, **k: None)
    hashes = ["h1", "h2", "h3", "h4"]
    texts = ["bad \ud800 text", "back\\\udc80slash", "caf\u00e9", "plain"]
    vectors = np.ones((4, 3), dtype=np.float32)

    saver = save.Saver(tmp_path, "model", 512)
    try:
        saver.add(hashes[:2], vectors[:2], texts[:2])
        saver.add(hashes[2:], vectors[2:], texts[2:])
    except UnicodeEncodeError as e:
        pytest.fail(f"a lone surrogate stopped the save: {e}")
    saver.close()

    again = save.Saver(tmp_path, "model", 512)
    assert again.known == set(hashes)
    assert again.manifest["shards"] == [1, 2]
    _, names, bodies = again._read([1, 2])
    assert names == hashes
    assert bodies == texts
    # valid text is stored exactly as before
    expected = json.dumps(texts[2:], ensure_ascii=False).encode("utf-8")
    assert (tmp_path / "texts-00002.json").read_bytes() == expected


def test_f234_power_cut_after_ordinary_shard_keeps_index_usable(tmp_path, monkeypatch):
    """A file renamed before its data was flushed is empty after the simulated power cut."""
    synced = set()
    real_fsync, real_replace = os.fsync, os.replace

    def fsync(fd):
        real_fsync(fd)
        st = os.fstat(fd)
        synced.add((st.st_ino, st.st_size))

    def replace(src, dst):
        st = os.stat(src)
        safe = (st.st_ino, st.st_size) in synced
        synced.clear()                           # file numbers can be used again
        real_replace(src, dst)
        if not safe:
            with open(dst, "wb"):
                pass                             # the name reached the disk, the data did not

    monkeypatch.setattr(save, "SHARD_ROWS", 2)
    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "replace", replace)

    savers = []
    try:
        first = save.Saver(tmp_path, "model", 128)
        savers.append(first)
        first.add(["aa", "bb"], np.ones((2, 4), dtype=np.float32), ["one", "two"])
        first.add_file({"p": "a.py", "s": 1, "m": 1, "c": [[1, 2, "aa"], [3, 4, "bb"]]})
        first.close()

        again = save.Saver(tmp_path, "model", 128)
        savers.append(again)
        assert again.known == {"aa", "bb"}
        assert again.done == {"a.py": (1, 1)}
        vectors, names, texts = again._read(again.manifest["shards"])
        assert vectors.shape == (2, 4)
        assert names == ["aa", "bb"]
        assert texts == ["one", "two"]
    finally:
        for saver in savers:
            saver.closed = True
            atexit.unregister(saver.close)


class FullDisk:
    """A reservation whose journal append fails."""
    append_handle = 1
    handles = {}

    def append(self, lines):
        raise OSError("disk full")


def test_f235_failed_append_keeps_ready_records(tmp_path, monkeypatch):
    monkeypatch.setattr(save.atexit, "register", lambda *args, **kwargs: None)
    saver = save.Saver(tmp_path, "model", 128)
    saver.add_file({"p": "a.py", "s": 1, "m": 2, "c": []})

    saver.reservation = FullDisk()
    with pytest.raises(OSError, match="disk full"):
        saver._commit()

    saver.reservation = None                     # the disk has room again
    saver.close()

    assert save.Saver(tmp_path, "model", 128).done == {"a.py": (1, 2)}


load_tests = direct_run.loader(globals(), skip=None if save else "save needs numpy")

if __name__ == "__main__":
    unittest.main()
