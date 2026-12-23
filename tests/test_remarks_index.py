try:
    import numpy  # noqa: F401  loaded before any patch of sys.modules: dropped from there, it cannot load twice in one process
except ImportError:
    numpy = None
import unittest

import direct_run

try:
    import numpy  # noqa: F401  loaded before any patch of sys.modules: dropped from there, it cannot load twice in one process
except ImportError:
    numpy = None
import concurrent.futures
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))


class FakeGpu:
    def __init__(self, *args, **kwargs):
        self.device = "fake"
        self.seconds = {"tokenise": 0.0, "card": 0.0}
        self.chunks = 0

    def embed(self, bodies):
        self.chunks += len(bodies)
        return [[0.0] for _ in bodies]


class FakeSaver:
    def __init__(self, *args):
        self.done = {}
        self.known = set()
        self.seconds = 0.0
        self.manifest = {"files": 0, "vectors": 0, "shards": []}

    def remove_files(self, names):
        pass

    def add(self, hashes, vecs, bodies):
        self.known.update(hashes)
        self.manifest["vectors"] += len(hashes)

    def add_file(self, record):
        self.manifest["files"] += 1

    def close(self):
        pass


def fake_scan(root, unseen):
    return ([(p.name, p.stat().st_size) for p in sorted(Path(root).iterdir())],)


@pytest.fixture
def index(monkeypatch):
    """The script with small stand-ins for its neighbours, so no model or card is needed."""
    embed = types.ModuleType("embed")
    embed.Gpu = FakeGpu
    count = types.ModuleType("count")
    count.bind_root = lambda root, out, names: Path(root)
    save = types.ModuleType("save")
    save.Saver = FakeSaver
    mp = types.ModuleType("meaning_packet")
    mp.CHUNK, mp.STEP = 1, 1
    mp.CODE = {".txt"}
    mp.MAX_FILE_BYTES = 1_000_000
    mp.file_chunks = lambda text: [(0, 1, text, "hash of " + text)]
    mp.folder_packet = types.SimpleNamespace(scan=fake_scan, printable=str)
    mp.code_packet = types.SimpleNamespace(decode=lambda data: (data.decode("utf-8"),))
    for module in (embed, count, save, mp):
        monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.delitem(sys.modules, "index", raising=False)
    import index as script
    yield script
    sys.modules.pop("index", None)


@pytest.fixture
def run(index, monkeypatch, tmp_path):
    root, out = tmp_path / "root", tmp_path / "index"
    root.mkdir()
    out.mkdir()
    (root / "good.txt").write_bytes(b"good")
    monkeypatch.setattr(sys, "argv", ["index.py", "build", str(root), str(out), "--model", "fake", "--meter", "0"])
    return root, index.main


def check_summary_then_exit(stopped, captured, error_name):
    assert isinstance(stopped.value.code, str)  # Python prints a text code and exits 1
    assert "1 file(s) could not be indexed" in stopped.value.code
    assert error_name in stopped.value.code
    assert "limited by" in captured.out
    assert "finished | index now holds 1 files" in captured.out
    assert "usage:" not in captured.err


def test_undecodable_file_is_reported_after_the_summary(run, capsys):
    root, main = run
    (root / "bad.txt").write_bytes(b"\xff")
    with pytest.raises(SystemExit) as stopped:
        main()
    check_summary_then_exit(stopped, capsys.readouterr(), "UnicodeDecodeError")


def test_other_file_error_is_reported_after_the_summary(run, index, monkeypatch, capsys):
    root, main = run
    (root / "bad.txt").write_bytes(b"bad")
    chunks = index.file_chunks

    def cut(text):
        if text == "bad":
            raise RuntimeError("cannot cut")
        return chunks(text)

    monkeypatch.setattr(index, "file_chunks", cut)
    with pytest.raises(SystemExit) as stopped:
        main()
    check_summary_then_exit(stopped, capsys.readouterr(), "RuntimeError")


def test_reader_crash_still_raises_its_own_error(run, monkeypatch, capsys):
    def no_pool(*args, **kwargs):
        raise RuntimeError("no threads")

    monkeypatch.setattr(concurrent.futures, "ThreadPoolExecutor", no_pool)
    with pytest.raises(RuntimeError, match="no threads"):
        run[1]()
    assert "finished |" not in capsys.readouterr().out


def test_clean_build_returns_normally(run, capsys):
    run[1]()
    assert "finished | index now holds 1 files" in capsys.readouterr().out


def test_help_says_how_to_turn_the_meter_off(index, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["index.py", "build", "--help"])
    with pytest.raises(SystemExit) as stopped:
        index.main()
    assert stopped.value.code == 0
    assert "0 turns it off" in " ".join(capsys.readouterr().out.split())
    assert "0 turns it off" in index.__doc__


if __name__ == "__main__":        # it uses pytest's own marks or fixtures
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
