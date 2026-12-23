import unittest

import direct_run

import errno
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))

import index  # noqa: E402


class FakeGpu:
    device = "fake"
    chunks = 0
    load_error = None
    embed_error = None

    def __init__(self, *args, **kwargs):
        if self.load_error:
            raise self.load_error
        self.seconds = {"tokenise": 0.0, "card": 0.0}

    def embed(self, bodies):
        if self.embed_error:
            raise self.embed_error
        return [[0.0] for _ in bodies]


class FakeSaver:
    add_error = None
    remove_error = None
    closed = 0

    def __init__(self, *args, **kwargs):
        self.done = {}
        self.known = set()
        self.seconds = 0.0
        self.manifest = {"files": 0, "vectors": 0, "shards": []}

    def remove_files(self, names):
        if self.remove_error:
            raise self.remove_error

    def add(self, hashes, vecs, bodies):
        if self.add_error:
            raise self.add_error
        self.known.update(hashes)

    def add_file(self, record):
        self.manifest["files"] += 1

    def close(self):
        type(self).closed += 1


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    root, out = tmp_path / "root", tmp_path / "out"
    root.mkdir()
    out.mkdir()
    source = root / "a.py"
    source.write_bytes(b"x = 1\n")

    class Gpu(FakeGpu):
        pass

    class Saver(FakeSaver):
        pass

    def go(unlisted=(), **errors):
        for name, error in errors.items():
            monkeypatch.setattr(Gpu if name in ("load_error", "embed_error") else Saver, name, error)

        def scan(folder, unseen=None):
            unseen.extend(unlisted)
            return ([("a.py", source.stat().st_size)],)

        monkeypatch.setattr(index.mp.folder_packet, "scan", scan)
        monkeypatch.setattr(index.count, "bind_root", lambda folder, *args: Path(folder))
        monkeypatch.setattr(index.gpu, "Gpu", Gpu)
        monkeypatch.setattr(index.save, "Saver", Saver)
        monkeypatch.setattr(index, "file_chunks", lambda text: [(0, 1, "x = 1", "hash1")])
        monkeypatch.setattr(sys, "argv", ["index.py", "build", str(root), str(out), "--model", "fake", "--meter", "0"])
        code = 0
        try:
            index.main()
        except SystemExit as exc:
            code = exc.code
        return code, capsys.readouterr().err, Saver

    return go


def check_failed_line(code, err, reason):
    assert code == 1
    assert "usage:" not in err
    assert len(err.splitlines()) == 1
    assert reason in err
    assert "saved" in err


def test_full_disk_during_build_exits_1(run):
    code, err, saver = run(add_error=OSError(errno.ENOSPC, "No space left on device"))
    check_failed_line(code, err, "No space left on device")
    assert saver.closed == 1


@pytest.mark.parametrize("error", [OSError("card went\naway"), ValueError("card went\naway")])
def test_card_error_during_build_exits_1(run, error):
    code, err, saver = run(embed_error=error)
    check_failed_line(code, err, "card went away")
    assert saver.closed == 1


def test_failure_while_removing_old_files_exits_1(run):
    code, err, _ = run(remove_error=OSError("disk gone"))
    check_failed_line(code, err, "disk gone")


def test_fault_before_indexing_still_exits_2(run):
    code, err, _ = run(load_error=OSError("no such model"))
    assert code == 2
    assert "usage:" in err
    assert "no such model" in err


def test_unlisted_folder_still_exits_3(run):
    code, err, _ = run(unlisted=["locked"])
    assert code == index.UNSEEN_EXIT == 3
    assert "build refused" in err


def test_good_build_still_succeeds(run):
    code, err, saver = run()
    assert code == 0
    assert err == ""
    assert saver.closed == 1


if __name__ == "__main__":        # it uses pytest's own marks or fixtures
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
