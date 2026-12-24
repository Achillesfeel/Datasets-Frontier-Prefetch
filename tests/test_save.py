"""Tests for save.py. Offline."""
import atexit
import ctypes
import errno
import json
import os
import subprocess
import sys
import tempfile
import tracemalloc
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import pytest

import reservation
import save

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts"


def test_journal_is_streamed_on_open(tmp_path):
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


CHILD = """
import sys
sys.path.insert(0, sys.argv[1])
import numpy as np
import save
s = save.Saver(sys.argv[2], "model", 8)
s.add(["bbbb"], np.ones((1, 4), dtype=np.float32), ["second"])
s.close()
"""


def second_writer(folder):
    return subprocess.run([sys.executable, "-c", CHILD, str(SCRIPTS), str(folder)],
                          capture_output=True, text=True, timeout=120)


def test_second_writer_is_refused(tmp_path):
    folder = tmp_path / "index"
    first = save.Saver(folder, "model", 8)
    atexit.unregister(first.close)
    try:
        first.add(["aaaa"], np.zeros((1, 4), dtype=np.float32), ["first"])
        run = second_writer(folder)
        assert run.returncode != 0, "a second process wrote the folder while the first still had it open"
        assert "another process" in run.stderr
        assert not (folder / "manifest.json").exists()
        assert not list(folder.glob("hashes-*"))
    finally:
        first.close()
    assert (folder / "hashes-00001.txt").read_text(encoding="ascii").split() == ["aaaa"]
    assert json.loads((folder / "manifest.json").read_text(encoding="utf-8"))["shards"] == [1]
    run = second_writer(folder)                      # the first writer has closed: the folder is free again
    assert run.returncode == 0, run.stderr
    assert json.loads((folder / "manifest.json").read_text(encoding="utf-8"))["shards"] == [1, 2]
    assert (folder / "hashes-00002.txt").read_text(encoding="ascii").split() == ["bbbb"]


def test_docstring_names_texts_file_and_memory():
    doc = save.__doc__
    layout = doc.split("Layout of an index folder:")[1]
    for name in save.shard_files(1):
        assert name in layout, f"{name} is written for every shard but missing from the documented layout"
    memory = doc.split("Each full shard")[0]
    assert "3 MB" in memory
    assert "text" in memory, "the memory sentence does not count the chunk texts held for the open shard"


def test_shard_closed_during_load_is_not_deleted(tmp_path, monkeypatch):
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


class CutTexts(list):
    """Stands in for Ctrl-C arriving inside add(): the second row's text never gets appended."""

    def append(self, item):
        if len(self) >= 1:
            raise KeyboardInterrupt
        super().append(item)


def test_interrupted_add_writes_equal_lengths(tmp_path, monkeypatch):
    monkeypatch.setattr(save.atexit, "register", lambda f: None)
    s = save.Saver(tmp_path, "model", 128)
    s.texts = CutTexts()
    vectors = [np.ones(4, dtype=np.float32), np.zeros(4, dtype=np.float32)]
    with pytest.raises(KeyboardInterrupt):
        s.add(["aaa", "bbb"], vectors, ["first", "second"])
    assert len(s.rows) == 2 and len(s.texts) == 1    # the state Ctrl-C leaves behind

    s.close()                                        # the dump at process end

    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["shards"] == [1]
    texts, vectors_name, hashes = save.shard_files(1)
    vec = np.load(tmp_path / vectors_name)
    names = (tmp_path / hashes).read_text(encoding="ascii").split()
    bodies = json.loads((tmp_path / texts).read_text(encoding="utf-8"))
    assert len(vec) == len(names) == len(bodies) == 1
    assert names == ["aaa"] and bodies == ["first"]
    assert manifest["vectors"] == 1


def test_restart_removes_merged_shard_files(tmp_path, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(save, "MERGE_AT", 2)
        m.setattr(save.Saver, "_remove", lambda self, name: False)   # another program has the old files open
        s = save.Saver(tmp_path, "model", 8)
        for h in ("a", "b"):
            s.add([h], [np.zeros(4, dtype=np.float32)], ["text " + h])
            s._write(1)
        s.close()
        atexit.unregister(s.close)
    assert s.manifest["shards"] == [3]                # the two small shards were merged into shard 3
    old = [name for n in (1, 2) for name in save.shard_files(n)]
    assert all((tmp_path / name).is_file() for name in old)      # and their files were left behind

    again = save.Saver(tmp_path, "model", 8)
    again.close()
    atexit.unregister(again.close)
    left = [name for name in old if (tmp_path / name).exists()]
    assert left == [], f"merged shard files not removed on restart: {left}"
    assert again.known == {"a", "b"}
    assert all((tmp_path / name).is_file() for name in save.shard_files(3))


def test_manifest_replace_retried(tmp_path, monkeypatch):
    monkeypatch.setattr(save.atexit, "register", lambda f: f)
    monkeypatch.setattr("time.sleep", lambda s: None)
    real, fails = os.replace, []

    def replace(src, dst):
        # a reader holds manifest.json open for the first two attempts, as on Windows
        if Path(dst).name == "manifest.json" and len(fails) < 2:
            fails.append(1)
            raise PermissionError(13, "Access is denied")
        return real(src, dst)

    monkeypatch.setattr(save.os, "replace", replace)
    s = save.Saver(tmp_path, "m", 8)
    s.add(["a", "b"], np.ones((2, 4), dtype=np.float32), ["x", "y"])
    s.add_file({"p": "f.py", "s": 1, "m": 1, "c": [[1, 2, "a"], [3, 4, "b"]]})
    s.close()                                # current code: PermissionError escapes here
    assert len(fails) == 2
    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["shards"] == [1]
    assert manifest["vectors"] == 2
    assert manifest["files"] == 1
    assert '"f.py"' in (tmp_path / "files.jsonl").read_text(encoding="utf-8")


def test_newest_record_is_last_in_journal(tmp_path, monkeypatch):
    monkeypatch.setattr(save.atexit, "register", lambda f: f)   # no dump at process end after tmp_path is gone
    folder = tmp_path / "index"
    vec = np.zeros(4, dtype=np.float32)

    first = save.Saver(folder, "model", 8)
    first.add(["a"], [vec], ["text a"])
    first.close()                                    # chunk "a" is now in a listed shard

    s = save.Saver(folder, "model", 8)
    assert "a" in s.known
    s.add(["b"], [vec], ["text b"])                  # chunk "b" is still pending
    s.add_file({"p": "f.py", "s": 2, "m": 2, "c": [[1, 2, "b"]]})   # version 2 waits for "b"
    s.add_file({"p": "f.py", "s": 3, "m": 3, "c": [[1, 2, "a"]]})   # version 3 needs only "a": ready
    s.close()

    last = None
    for line in (folder / "files.jsonl").read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        if r["p"] == "f.py":
            last = r
    assert last is not None
    assert (last["s"], last["m"]) == (3, 3), f"the older record was written last: {last}"
    assert last["c"] == [[1, 2, "a"]]
    assert s.done["f.py"] == (3, 3)

    again = save.Saver(folder, "model", 8)           # what a restart loads
    assert again.done["f.py"] == (3, 3)


def test_retry_after_failed_append_starts_on_fresh_line(tmp_path, monkeypatch):
    s = save.Saver(tmp_path, "m", 8)
    s.add_file({"p": "a.py", "s": 1, "m": 1, "c": []})
    s._files()
    assert "a.py" in s.done

    real = open
    state = {"fail": True}

    def flaky(file, mode="r", *args, **kwargs):
        if state["fail"] and mode == "a" and str(file).endswith("files.jsonl"):
            state["fail"] = False
            with real(file, "a", encoding="utf-8") as fh:
                fh.write('{"p":"a.py","del')            # the part that reached the disk before it filled
            raise OSError(28, "No space left on device")
        return real(file, mode, *args, **kwargs)

    monkeypatch.setattr(save, "open", flaky, raising=False)
    with pytest.raises(OSError):
        s.remove_files(["a.py"])
    s.remove_files(["a.py"])                             # space was freed: the same process tries again
    s.closed = True                                      # no dump at process end

    again = save.Saver(tmp_path, "m", 8)
    again.closed = True
    assert "a.py" not in again.done                      # the removal must survive the failed first append


def test_failed_last_shard_still_commits(tmp_path, monkeypatch):
    monkeypatch.setattr(save, "SHARD_ROWS", 2)
    s = save.Saver(tmp_path, "model", 8)
    v = np.ones(4, dtype=np.float32)
    s.add(["h1", "h2"], [v, v], ["t1", "t2"])           # a full shard: written and listed at once
    s.add_file({"p": "a.py", "s": 1, "m": 1, "c": [[1, 2, "h1"]]})   # all chunks on disk: ready
    s.add(["h3"], [v], ["t3"])                          # the part-filled shard left for close()

    real, state = save.os.replace, {"fail": True}

    def replace(src, dst):
        if state["fail"] and "manifest" not in Path(dst).name:
            raise PermissionError("file held by another program")
        return real(src, dst)

    monkeypatch.setattr(save.os, "replace", replace)
    try:
        with pytest.raises(PermissionError):
            s.close()
        journal = tmp_path / "files.jsonl"
        text = journal.read_text(encoding="utf-8") if journal.is_file() else ""
        assert '"a.py"' in text, "the ready record was dropped when the last shard write failed"
        assert not s.closed, "a failed close must be retryable"

        state["fail"] = False
        s.close()
        assert s.closed
        shards = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))["shards"]
        assert shards == [1, 2]
        assert (tmp_path / "hashes-00002.txt").read_text(encoding="ascii").split() == ["h3"]
    finally:
        atexit.unregister(s.close)


def test_cut_off_line_does_not_swallow_next_record(tmp_path):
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


def test_lone_surrogate_is_saved(tmp_path, monkeypatch):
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


def test_power_cut_after_ordinary_shard_keeps_index_usable(tmp_path, monkeypatch):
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
    """Where nothing is reserved (not Windows): a reservation whose journal append fails once."""
    append_handle = 1
    handles = {}
    failed = False

    def __init__(self, folder):
        self.journal = folder / "files.jsonl"

    def append(self, lines):
        if not self.failed:
            self.failed = True
            raise OSError("the reserved append failed: disk full")
        with open(self.journal, "ab") as fh:
            fh.write(lines.encode("utf-8"))

    def release(self):
        pass


def full_once(tmp_path):
    """The holder's own reservation on Windows, where the disk is full for the first write through its handle."""
    if os.name != "nt":
        return FullDisk(tmp_path)
    held = reservation.Reservation(tmp_path)
    held.open_append()
    assert held.append_handle, held.notes
    real, failed = held.k32.WriteFile, []

    def write(handle, data, size, done, overlapped):
        if failed:
            return real(handle, data, size, done, overlapped)
        failed.append(size)
        ctypes.set_last_error(112)               # ERROR_DISK_FULL
        return 0
    held.k32.WriteFile = write
    return held


def test_failed_append_keeps_ready_records(tmp_path, monkeypatch):
    monkeypatch.setattr(save.atexit, "register", lambda *args, **kwargs: None)
    saver = save.Saver(tmp_path, "model", 128)
    saver.add_file({"p": "a.py", "s": 1, "m": 2, "c": []})

    saver.reservation = full_once(tmp_path)
    try:
        with pytest.raises(OSError, match="the reserved append failed"):
            saver._commit()
        saver.close()                            # the disk has room again: the retry goes through the same reservation
    finally:
        saver.reservation.release()

    assert (tmp_path / "files.jsonl").read_bytes() == b'{"p":"a.py","s":1,"m":2,"c":[]}\n'     # once, and whole
    assert save.Saver(tmp_path, "model", 128).done == {"a.py": (1, 2)}


def run(folder):
    s = save.Saver(folder, "model", 8)
    s.add(["a", "b"], [np.zeros(4), np.ones(4)], ["x", "y"])
    s.close()                                        # one shard (three files) and the manifest
    assert (folder / "manifest.json").is_file()


def test_full_fsync_on_macos(tmp_path, monkeypatch):
    full, plain, real = [], [], os.fsync

    def fake_fcntl(fd, op):
        os.fstat(fd)                                 # the file is still open
        full.append(op)
        return 0

    def counted(fd):
        plain.append(fd)
        real(fd)

    # stand in for macOS: a fcntl module that has F_FULLFSYNC (there is none on Windows or Linux)
    mac = types.SimpleNamespace(F_FULLFSYNC=51, fcntl=fake_fcntl, LOCK_EX=2, LOCK_NB=4, flock=lambda fd, op: None)
    monkeypatch.setattr(save, "fcntl", mac, raising=False)
    monkeypatch.setattr(save.os, "fsync", counted)
    run(tmp_path / "a")
    assert len(full) >= 4, "shard files and manifest were not flushed with F_FULLFSYNC"
    assert set(full) == {51}
    assert not plain, "plain fsync used although F_FULLFSYNC worked"

    def refused(fd, op):
        raise OSError(25, "not supported here")

    # a file system that refuses it: fall back to fsync, do not fail the save
    monkeypatch.setattr(save, "fcntl", types.SimpleNamespace(F_FULLFSYNC=51, fcntl=refused, LOCK_EX=2, LOCK_NB=4, flock=lambda fd, op: None), raising=False)
    run(tmp_path / "b")
    assert len(plain) >= 4


# every plain attribute a Saver has once it is built
PLAIN = ("stale", "reservation", "done", "torn", "rows", "hashes", "texts", "pending", "waiting", "ready", "held",
         "unlisted", "seconds", "closed", "known", "counts", "manifest")


def record(name, *hashes):
    return {"p": name, "s": 1, "m": 1, "c": [[1, 2, h] for h in hashes]}


def journal(folder):
    """Each line of files.jsonl, parsed; None for a line that cannot be read."""
    out = []
    for line in (folder / "files.jsonl").read_bytes().split(b"\n")[:-1]:
        try:
            out.append(json.loads(line))
        except ValueError:
            out.append(None)
    return out


class Review(unittest.TestCase):
    def setUp(self):
        # a Saver whose close failed keeps writer.lock open, so Windows cannot delete the folder yet
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        patch = mock.patch.object(save.atexit, "register", lambda f: f)
        patch.start()
        self.addCleanup(patch.stop)

    def build(self, *names, model="model"):
        """One closed run: a one-row shard per call, and a finished file for each name."""
        s = save.Saver(self.dir, model, 8)
        s.add(list(names), [np.ones(4, dtype=np.float32)] * len(names), ["text of " + n for n in names])
        for n in names:
            s.add_file(record(n + ".py", n))
        s.close()
        return s

    def test_methods_run_only_on_a_saver_with_every_attribute(self):
        """Structural: the stale sweep and the journal repair call methods from the constructor, so every plain
        attribute has to be there by then."""
        self.build("a")
        (self.dir / "texts-00000.json").write_text("[]", encoding="utf-8")          # left by a kill after a merge
        with open(self.dir / "files.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record("lost.py", "never-saved")) + "\n")           # its chunks are in no shard
        seen = {}
        real_remove, real_records = save.Saver._remove, save.Saver._records

        def remove(self, name):
            seen["_remove"] = [a for a in PLAIN if not hasattr(self, a)]
            return real_remove(self, name)

        def records(self, ready):
            seen["_records"] = [a for a in PLAIN if not hasattr(self, a)]
            return real_records(self, ready)

        with mock.patch.object(save.Saver, "_remove", remove), mock.patch.object(save.Saver, "_records", records):
            s = save.Saver(self.dir, "model", 8)
        self.assertEqual(sorted(seen), ["_records", "_remove"], "the recovery path did not run")
        self.assertEqual(seen, {"_remove": [], "_records": []})
        self.assertFalse((self.dir / "texts-00000.json").exists())
        self.assertNotIn("lost.py", s.done)
        s.close()

    def test_refused_second_saver_leaves_the_failed_one_its_rows(self):
        self.build("a")
        first = save.Saver(self.dir, "model", 8)
        first.add(["b"], [np.ones(4, dtype=np.float32)], ["text of b"])
        first.add_file(record("b.py", "b"))
        with mock.patch.object(save.os, "replace", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            with self.assertRaises(OSError):
                first.close()                        # the disk is full: its rows stay in memory
        with self.assertRaises(SystemExit):
            save.Saver(self.dir, "another-model", 8)     # refused: it never takes the folder over
        self.assertFalse(first.closed, "a Saver that was refused closed the one holding unsaved rows")
        first.close()
        self.assertEqual(json.loads((self.dir / "manifest.json").read_text(encoding="utf-8"))["shards"], [1, 2])
        self.assertIn(record("b.py", "b"), journal(self.dir))

    def test_second_saver_that_opens_still_takes_over(self):
        self.build("a")
        first = save.Saver(self.dir, "model", 8)
        first.add(["b"], [np.ones(4, dtype=np.float32)], ["text of b"])
        with mock.patch.object(save.os, "replace", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            with self.assertRaises(OSError):
                first.close()
        second = save.Saver(self.dir, "model", 8)
        self.assertTrue(first.closed)
        self.assertIsNone(first.lock)
        second.close()

    def test_bytes_that_are_not_utf8_in_the_journal_are_a_cut_off_line(self):
        self.build("a")
        with open(self.dir / "files.jsonl", "ab") as fh:
            fh.write(b'{"p":"mid\xff\xfe.py","s":1\n')                      # garbage in the middle
            fh.write(json.dumps(record("after.py")).encode("ascii") + b"\n")
            fh.write(b'{"p":"tail.py","s":1,"m":1,"c":[[1,2,"\xc3')        # the tail a power cut left
        s = save.Saver(self.dir, "model", 8)         # before the fix: UnicodeDecodeError here, on every start
        self.assertEqual(sorted(s.done), ["a.py", "after.py"])
        s.remove_files(["after.py"])
        s.close()
        self.assertEqual(journal(self.dir)[-1], {"p": "after.py", "deleted": True}, "the cut-off tail swallowed the next record")
        again = save.Saver(self.dir, "model", 8)
        self.assertEqual(sorted(again.done), ["a.py"])
        again.close()

    def other_names(self):
        """Another naming of the hashes file: every load has to follow shard_files."""
        patch = mock.patch.object(save, "shard_files", lambda n: (f"texts-{n:05d}.json", f"vectors-{n:05d}.npy", f"names-{n:05d}.txt"))
        patch.start()
        self.addCleanup(patch.stop)

    def test_hashes_are_loaded_by_the_name_shard_files_gives(self):
        self.other_names()
        self.build("a")
        self.assertTrue((self.dir / "names-00001.txt").is_file())
        s = save.Saver(self.dir, "model", 8)         # before the fix: hashes-00001.txt is not found
        self.assertEqual((s.known, s.counts), ({"a"}, {1: 1}))
        s.close()

    def test_reload_after_the_manifest_changed_uses_the_same_name(self):
        self.other_names()
        self.build("a")
        older = (self.dir / "manifest.json").read_bytes()
        self.build("b")
        newer = (self.dir / "manifest.json").read_bytes()
        (self.dir / "manifest.json").write_bytes(older)      # the list as it was before another program closed shard 2
        real = open

        def opened(file, *args, **kwargs):
            if Path(file).name == "files.jsonl":
                (self.dir / "manifest.json").write_bytes(newer)      # shard 2 is listed while the journal is read
            return real(file, *args, **kwargs)

        with mock.patch.object(save, "open", opened, create=True):
            s = save.Saver(self.dir, "model", 8)
        self.assertEqual((s.known, s.counts), ({"a", "b"}, {1: 1, 2: 1}))
        self.assertEqual(sorted(s.done), ["a.py", "b.py"])
        s.close()
        self.assertNotIn({"p": "b.py", "deleted": True}, journal(self.dir), "an intact file was written off")

    def test_shard_rename_is_retried_while_a_scanner_has_the_new_file(self):
        real, fails, sleeps = os.replace, [], []

        def replace(src, dst):
            # a scanner opens the fresh vectors file for the first two attempts, as on Windows
            if Path(dst).name == "vectors-00001.npy" and len(fails) < 2:
                fails.append(1)
                raise PermissionError(13, "Access is denied")
            return real(src, dst)

        s = save.Saver(self.dir, "model", 8)
        s.add(["a"], [np.ones(4, dtype=np.float32)], ["text of a"])
        s.add_file(record("a.py", "a"))
        with mock.patch.object(save.os, "replace", replace), mock.patch("time.sleep", sleeps.append):
            s.close()                                # before the fix: PermissionError ends the run here
        self.assertEqual((len(fails), len(sleeps)), (2, 2))
        self.assertTrue(s.closed)
        again = save.Saver(self.dir, "model", 8)
        self.assertEqual((again.known, sorted(again.done)), ({"a"}, ["a.py"]))
        again.close()

    @unittest.skipUnless(os.name == "nt", "only Windows appends through a reserved handle")
    def test_reserved_append_after_a_cut_off_one_keeps_its_first_record(self):
        first = save.Saver(self.dir, "model", 8)
        first.add_file(record("a.py"))
        first.add_file(record("b.py"))
        first.close()
        s = save.Saver(self.dir, "model", 8)
        res = reservation.Reservation(self.dir)
        self.addCleanup(res.release)
        res.open_append()
        self.assertIsNotNone(res.append_handle, res.notes)
        s.reservation = res
        whole = res.append

        def part(text):
            whole(text[:len(text) // 2])             # some bytes land, then the disk is full
            raise OSError(errno.EIO, "the reserved append failed: wrote 13 of 27 bytes")

        with mock.patch.object(res, "append", part):
            with self.assertRaises(OSError):
                s.remove_files(["a.py"])
        self.assertFalse((self.dir / "files.jsonl").read_bytes().endswith(b"\n"), "the test left no cut-off line")
        s.remove_files(["b.py"])                     # the next try, through the same handle
        self.assertNotIn("b.py", s.done)
        s.close()
        res.release()
        self.assertEqual(journal(self.dir)[-1], {"p": "b.py", "deleted": True}, "the record was glued to the cut-off line")
        again = save.Saver(self.dir, "model", 8)
        self.assertNotIn("b.py", again.done, "the removed file is back in the index")
        again.close()


WINDOWS = os.name == "nt"


@unittest.skipUnless(WINDOWS, "reservations exist on Windows only")
class HalfWrittenReservedAppend(unittest.TestCase):
    # as the plain journal path does, the reserved one ends a cut-off line before it tries again. Without that
    # the record joins the half line and is not read back.
    def test_a_record_cut_off_by_a_full_disk_is_whole_after_the_retry(self):
        scratch = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(scratch.cleanup)
        folder = Path(scratch.name)
        with mock.patch.object(save.atexit, "register"):
            saver = save.Saver(folder, "model", 128)
            saver.add_file({"p": "a.py", "s": 1, "m": 2, "c": []})
            held = reservation.Reservation(folder)
            self.addCleanup(held.release)
            held.open_append()
            self.assertTrue(held.append_handle, held.notes)
            real, cut = held.k32.WriteFile, []

            def write(handle, data, size, done, overlapped):
                if cut:
                    return real(handle, data, size, done, overlapped)
                cut.append(size)
                real(handle, data, size // 2, done, overlapped)     # the disk filled in the middle of the line
                ctypes.set_last_error(112)                          # ERROR_DISK_FULL
                return 0
            held.k32.WriteFile = write
            saver.reservation = held
            with self.assertRaises(OSError):
                saver._commit()
            self.assertEqual((folder / "files.jsonl").read_bytes(), b'{"p":"a.py","s":')
            saver.close()                                           # room again: the same reservation
            held.release()
            again = save.Saver(folder, "model", 128)
            again.close()
        self.assertEqual(again.done, {"a.py": (1, 2)})


class Killed(BaseException):
    """Stands in for a task kill: nothing after it runs, not even the dump at process end."""


def record_kill(name, *hashes, size=1):
    return {"p": name, "s": size, "m": 1, "c": [[1, 2, h] for h in hashes]}


def on_disk(folder):
    """What a restart finds: (chunks in listed shards, the last record of each file)."""
    known, files = set(), {}
    if (folder / "manifest.json").is_file():
        for n in json.loads((folder / "manifest.json").read_text(encoding="utf-8"))["shards"]:
            known.update((folder / f"hashes-{n:05d}.txt").read_text(encoding="ascii").split())
    if (folder / "files.jsonl").is_file():
        for line in (folder / "files.jsonl").read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            files.pop(r["p"], None)
            if not r.get("deleted"):
                files[r["p"]] = r
    return known, files


def missing(folder):
    known, files = on_disk(folder)
    return sorted(p for p, r in files.items() if any(c[2] not in known for c in r["c"]))


class KillTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def open(self, folder=None):
        s = save.Saver(folder or self.dir, "model", 256)
        atexit.unregister(s.close)
        return s

    def index(self, s, name, *hashes, size=1):
        s.add(hashes, np.ones((len(hashes), 4), dtype=np.float32), [f"{name}\n{h}" for h in hashes])
        s.add_file(record_kill(name, *hashes, size=size))

    def test_kill_at_any_step_leaves_no_record_without_its_vectors(self):
        """Files.jsonl was appended before manifest.json listed the shard."""
        real_replace, real_records = os.replace, save.Saver._records
        for last in ("_write", "close"):
            for step in range(1, 30):
                folder = self.dir / f"{last}-{step}"
                s = self.open(folder)
                self.index(s, "a.py", "h1", "h2")
                s._write(2)
                self.index(s, "b.py", "h3")
                left = [step]

                def tick(real):
                    def call(*args):
                        left[0] -= 1
                        if left[0] == 0:
                            raise Killed
                        return real(*args)
                    return call

                with mock.patch.object(save.os, "replace", tick(real_replace)), \
                        mock.patch.object(save.Saver, "_records", tick(real_records)):
                    try:
                        s._write(1) if last == "_write" else s.close()
                        killed = False
                    except Killed:
                        killed = True
                with self.subTest(last=last, killed_at_step=step):
                    self.assertEqual(missing(folder), [])
                    again = self.open(folder)
                    self.assertIn("a.py", again.done)
                    self.assertEqual(again.manifest["files"], len(again.done))
                    if "b.py" not in again.done:
                        self.index(again, "b.py", "h3")
                    again.close()
                    self.assertEqual(missing(folder), [])
                    self.assertEqual(sorted(on_disk(folder)[1]), ["a.py", "b.py"])
                if not killed:
                    break
            else:
                self.fail("the step count never ran out")

    def test_a_failed_manifest_write_is_retried_before_records_at_close(self):
        s = self.open()
        self.index(s, "a.py", "h1")
        real = os.replace

        def replace(tmp, dest):                              # by name: the shard files land as in a real run
            if Path(dest).name == "manifest.json":
                raise PermissionError("busy")
            real(tmp, dest)
        with mock.patch.object(save.os, "replace", replace), \
                mock.patch("time.sleep"):                    # the write waits for a busy manifest before it gives up
            with self.assertRaises(PermissionError):
                s._write(1)
        self.assertEqual(sorted(p.name for p in self.dir.glob("*-00001.*")), ["hashes-00001.txt", "texts-00001.json", "vectors-00001.npy"])
        self.assertFalse((self.dir / "manifest.json").exists())
        with mock.patch.object(save.os, "replace", side_effect=Killed), self.assertRaises(Killed):
            s.close()
        s.lock = None                                        # a killed process gives its writer lock up
        self.assertEqual(missing(self.dir), [])

    def test_a_failed_manifest_write_is_retried_before_records_in_add_file(self):
        """The 200-record batch was written with no check that the manifest on disk lists their shard."""
        s = self.open()
        self.index(s, "a.py", "h1")
        real, busy = os.replace, [True]

        def replace(tmp, dest):
            if busy[0] and Path(dest).name == "manifest.json":
                raise PermissionError("busy")
            real(tmp, dest)
        with mock.patch.object(save.os, "replace", replace), mock.patch("time.sleep"):
            with self.assertRaises(PermissionError):
                s._write(1)
            for i in range(250):                            # the holder carries on; the manifest stays busy
                try:
                    s.add_file(record_kill(f"f{i}.py", "h1"))
                except PermissionError:
                    pass
                self.assertEqual(missing(self.dir), [], f"after file {i + 1}")
            busy[0] = False
            s.add_file(record_kill("last.py", "h1"))
        self.assertEqual(missing(self.dir), [])
        self.assertEqual(len(on_disk(self.dir)[1]), 251)    # none of the queued records was lost
        s.close()
        self.assertEqual(missing(self.dir), [])
        self.assertEqual(sorted(self.open().done), sorted(["a.py", "last.py"] + [f"f{i}.py" for i in range(250)]))

    def damage(self, tail=""):
        """The folder an earlier version left after such a kill."""
        s = self.open()
        self.index(s, "a.py", "h1")
        s.close()
        with open(self.dir / "files.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record_kill("lost.py", "h9")) + "\n" + tail)

    def test_an_index_already_damaged_redoes_the_file(self):
        """Both readers must see it: Saver.done (index.py) and the journal itself (holder.py)."""
        for tail in ("", '{"p":"cut'):
            with self.subTest(tail=tail):
                (self.dir / "files.jsonl").unlink(missing_ok=True)
                (self.dir / "manifest.json").unlink(missing_ok=True)
                self.damage(tail)
                s = self.open()
                self.assertEqual(sorted(s.done), ["a.py"])
                self.assertEqual(missing(self.dir), [])
                self.assertEqual(sorted(on_disk(self.dir)[1]), ["a.py"])

    def test_a_sound_index_is_not_written_to_on_load(self):
        s = self.open()
        self.index(s, "a.py", "h1")
        s.close()
        self.index(s := self.open(), "a.py", "h2", size=2)      # an edit: the older record is replaced
        s.close()
        before = {p.name: p.read_bytes() for p in self.dir.iterdir()}
        self.assertEqual(self.open().done, {"a.py": (2, 1)})
        self.assertEqual({p.name: p.read_bytes() for p in self.dir.iterdir()}, before)

    @unittest.skipUnless(os.name == "nt", "only Windows reserves files")
    def test_a_reserved_orphan_shard_does_not_block_the_redo(self):
        """The holder reserves every shard file it finds, listed or not, so its number cannot be written again."""
        s = self.open()
        self.index(s, "a.py", "h1")
        s.close()
        (self.dir / "texts-00002.json").write_text("[]", encoding="utf-8")   # killed after the first rename
        s = self.open()
        s.reservation = reservation.Reservation(self.dir)
        self.addCleanup(s.reservation.release)
        s.reservation.hold_all()
        s.reservation.open_append()
        self.index(s, "b.py", "h2")
        s._write(1)
        self.assertEqual(s.manifest["shards"], [1, 3])
        self.assertEqual(missing(self.dir), [])
        self.assertEqual(sorted(self.open().done), ["a.py", "b.py"])


def rows_on_disk(folder):
    """Every row a restart loads, in its order: (hash, text, vector)."""
    out = []
    for n in json.loads((folder / "manifest.json").read_text(encoding="utf-8"))["shards"]:
        names = (folder / f"hashes-{n:05d}.txt").read_text(encoding="ascii").split()
        texts = json.loads((folder / f"texts-{n:05d}.json").read_text(encoding="utf-8"))
        vec = np.load(folder / f"vectors-{n:05d}.npy")
        assert len(names) == len(texts) == len(vec)
        out += zip(names, texts, vec.tolist())
    return out


class SmallShardTests(unittest.TestCase):
    """Every small re-index left one more three-file shard, for good."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.want = []

    def open(self, folder=None):
        s = save.Saver(folder or self.dir, "model", 256)
        atexit.unregister(s.close)
        return s

    def no_sync(self):
        """For long runs of edits in tests about a killed process or the shard count: only a power cut needs the sync."""
        return mock.patch.object(save.os, "fsync", lambda fd: None)

    def edit(self, s, i, rows=1):
        """One small re-index as holder.py does it: queue the new chunks, then write them at once."""
        names = [f"h{i}-{k}" for k in range(rows)]
        texts = [f"f{i}.py\n\u00e9 {h}" for h in names]
        vec = np.random.default_rng(i).random((rows, 4), dtype=np.float32)
        s.add(names, vec, texts)
        s.add_file(record_kill(f"f{i}.py", *names))
        s._write(len(s.rows))
        self.want += zip(names, texts, vec.astype(np.float16).tolist())

    def files(self, folder=None):
        return sorted(p.name for p in (folder or self.dir).iterdir() if p.name.startswith(("vectors-", "hashes-", "texts-")))

    def stamps(self, n):
        """When each of a shard's three files was written, and what is in it."""
        return [(p.stat().st_mtime_ns, p.read_bytes()) for p in (self.dir / name for name in save.shard_files(n))]

    def check(self, s):
        self.assertEqual(rows_on_disk(self.dir), self.want)          # same rows, same order: ties rank as before
        self.assertEqual(missing(self.dir), [])
        self.assertEqual(s.manifest["vectors"], len(self.want))
        self.assertEqual(s.manifest["shards"], sorted(set(s.manifest["shards"])))

    def test_repeated_small_writes_keep_the_shard_count_bounded(self):
        """300 edits: 300 shards and 900 files before, at most 15 shards and 45 files now."""
        s, most = self.open(), 0
        with self.no_sync():
            for i in range(300):
                self.edit(s, i)
                most = max(most, len(s.manifest["shards"]))
        self.assertLess(most, 16, f"{most} shards after 300 small writes")
        self.assertEqual(len(self.files()), 3 * len(s.manifest["shards"]))
        self.check(s)
        self.assertEqual(self.open().done, s.done)

    def test_merged_shards_fill_up_and_are_then_left_alone(self):
        with mock.patch.object(save, "SHARD_ROWS", 64), self.no_sync():
            s, full = self.open(), {}
            for i in range(300):
                self.edit(s, i, rows=1 + i % 5)
                self.assertLess(len(s.manifest["shards"]), len(self.want) / 32 + 16)
                for n in s.manifest["shards"]:               # at half a shard or more it is no longer merged
                    if s.counts[n] >= 32 and n not in full:
                        full[n] = self.stamps(n)
            self.assertLessEqual(max(s.counts.values()), 64)         # never larger than a full shard
            self.assertGreater(len(full), 10)
            self.assertLessEqual(set(full), set(s.manifest["shards"]))
            self.assertEqual({n: self.stamps(n) for n in full}, full, "a full shard was written again")
        self.check(s)

    def test_an_index_with_many_small_shards_is_merged_at_the_next_write(self):
        s = self.open()
        with mock.patch.object(save, "MERGE_AT", 10 ** 9), self.no_sync():           # what an earlier version left
            for i in range(200):
                self.edit(s, i)
        self.assertEqual(len(s.manifest["shards"]), 200)
        s = self.open()
        with mock.patch.object(save, "SHARD_ROWS", 64):
            self.edit(s, 200)
        self.assertEqual(len(s.manifest["shards"]), 7)               # six of 32 rows and the rest
        self.assertEqual(len(self.files()), 21)
        self.check(s)

    def test_kill_at_any_step_of_a_merge_loses_nothing(self):
        steps = ("replace", "unlink")
        for step in range(1, 200):
            folder = self.dir / str(step)
            s, self.want = self.open(folder), []
            with self.no_sync():
                for i in range(15):
                    self.edit(s, i)
            left = [step]

            def tick(real):
                def call(*args, **kw):
                    left[0] -= 1
                    if left[0] == 0:
                        raise Killed
                    return real(*args, **kw)
                return call
            with mock.patch.multiple(save.os, **{name: tick(getattr(os, name)) for name in steps}):
                try:
                    self.edit(s, 15)
                    killed = False
                except Killed:
                    killed = True
            with self.subTest(killed_at_step=step):
                self.assertEqual(missing(folder), [])
                again = self.open(folder)
                self.assertLessEqual({f"f{i}.py" for i in range(15)}, set(again.done))
                self.assertEqual(rows_on_disk(folder)[:15], self.want[:15])
                self.edit(again, 16)
                self.assertEqual(rows_on_disk(folder)[:15], self.want[:15])
                if killed:                                   # one more edit, as any index gets: the merge is done again
                    self.edit(again, 17)
                    self.assertLess(len(again.manifest["shards"]), 16)
                self.assertEqual(len(self.files(folder)), 3 * len(again.manifest["shards"]), "a killed merge left shard files for good")
                self.assertEqual(missing(folder), [])
            if not killed:
                self.assertGreater(step, 40)                         # the merge and its 48 removals were reached
                break
        else:
            self.fail("the step count never ran out")

    def test_the_manifest_is_flushed_before_a_merged_shard_is_removed(self):
        """A power cut keeps only what was flushed. busy: the merge's own manifest write fails and the next edit's lists it."""
        real_sync, real_replace, real_unlink = os.fsync, os.replace, os.unlink
        for busy in (False, True):
            with self.subTest(busy=busy):
                folder = self.dir / str(busy)
                s, self.want = self.open(folder), []
                for i in range(15):
                    self.edit(s, i)
                tmp, flushed, durable, removed = folder / "manifest.json.tmp", [None], [None], []

                def fsync(fd):
                    real_sync(fd)
                    if tmp.exists() and os.path.samestat(os.fstat(fd), os.stat(tmp)):
                        flushed[0] = tmp.read_bytes()

                def replace(src, dest):
                    if Path(dest).name == "manifest.json":
                        if busy and s.counts.get(17) and not s.counts.get(18):
                            raise PermissionError("busy")
                        durable[0] = Path(src).read_bytes() == flushed[0]
                    real_replace(src, dest)

                def unlink(path, *args, **kw):
                    if Path(path).suffix != ".tmp":
                        removed.append((Path(path).name, durable[0]))
                    real_unlink(path, *args, **kw)
                with mock.patch.multiple(save.os, fsync=fsync, replace=replace, unlink=unlink):
                    self.edit(s, 15)
                    if busy:
                        self.assertEqual(removed, [])
                        self.edit(s, 16)
                self.assertEqual(len(removed), 48)
                self.assertEqual([name for name, safe in removed if not safe], [], "removed before the manifest was flushed")
                self.assertEqual(rows_on_disk(folder), self.want)

    def test_a_merge_that_fails_does_not_fail_the_write(self):
        """The new chunks are saved before the merge, which is tried again later."""
        real = os.replace
        for bad in ("vectors-00017.npy", "manifest.json"):
            with self.subTest(bad=bad):
                folder = self.dir / bad
                s, self.want = self.open(folder), []
                for i in range(15):
                    self.edit(s, i)

                def replace(tmp, dest):
                    if Path(dest).name == bad and (folder / "hashes-00016.txt").exists() and s.counts.get(16):
                        if bad != "manifest.json" or s.counts.get(17):
                            raise PermissionError("busy")
                    real(tmp, dest)
                with mock.patch.object(save.os, "replace", replace):
                    self.edit(s, 15)
                self.assertEqual(rows_on_disk(folder), self.want)
                self.assertEqual(missing(folder), [])
                self.edit(s, 16)
                self.assertEqual(rows_on_disk(folder), self.want)
                self.assertEqual(missing(folder), [])
                self.assertLessEqual(len(s.manifest["shards"]), 2)

    @unittest.skipUnless(os.name == "nt", "only Windows reserves files, and only there does a reader block a removal")
    def test_a_reserved_index_is_merged_and_a_file_being_read_is_removed_later(self):
        s = self.open()
        self.edit(s, 0)
        s.reservation = reservation.Reservation(self.dir)
        self.addCleanup(s.reservation.release)
        s.reservation.hold_all()
        s.reservation.open_append()
        with open(self.dir / "texts-00001.json", "rb"):
            for i in range(1, 16):
                self.edit(s, i)
            self.assertEqual(len(s.manifest["shards"]), 1)
            self.assertIn("texts-00001.json", self.files())
        for i in range(16, 31):
            self.edit(s, i)
        self.assertEqual(len(self.files()), 3)
        self.assertEqual(sorted(s.reservation.handles), self.files())      # one handle a piece, none for removed ones
        self.assertTrue(all(reservation.blocked(self.dir / name) for name in self.files()))
        self.check(s)
