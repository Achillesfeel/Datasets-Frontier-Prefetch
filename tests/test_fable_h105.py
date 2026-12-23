try:
    import numpy  # noqa: F401  loaded before any patch of sys.modules: dropped from there, it cannot load twice in one process
except ImportError:
    numpy = None
import unittest

import direct_run

import importlib.util
import sys
import types
import unittest.mock
from pathlib import Path

scripts = Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"
sys.path.insert(0, str(scripts))
stubs = {"embed": types.ModuleType("embed")}
if importlib.util.find_spec("numpy") is None:
    stubs["numpy"] = types.ModuleType("numpy")
with unittest.mock.patch.dict(sys.modules, stubs):
    spec = importlib.util.spec_from_file_location("index", scripts / "index.py")
    index = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(index)


class FakeSaver:
    def __init__(self, out, model, max_tokens):
        FakeSaver.last = self
        self.done, self.known, self.pending, self.seconds, self.added = {"locked.py": (1, 1)}, set(), set(), 0.0, []
        self.removed = []
        self.manifest = {"files": 1, "vectors": 0, "shards": []}

    def add(self, hashes, vectors, texts):
        pass

    def add_file(self, record):
        self.added.append(record["p"])

    def remove_files(self, rels):
        self.removed.extend(rels)

    def close(self):
        pass


def test_h105_unreadable_file_is_reported(tmp_path, monkeypatch, capsys):
    root, out = tmp_path / "tree", tmp_path / "idx"
    root.mkdir()
    out.mkdir()
    for name in ("ok.py", "locked.py"):
        (root / name).write_text("x = 1\n", encoding="utf-8")
    files = [(n, (root / n).stat().st_size) for n in ("ok.py", "locked.py")]
    fake_mp = types.SimpleNamespace(folder_packet=types.SimpleNamespace(scan=lambda r, **kw: (files,)), CODE={".py"}, MAX_FILE_BYTES=10 ** 9,
                                    code_packet=types.SimpleNamespace(decode=lambda data: (data.decode("utf-8"), None)))
    fake_gpu = types.SimpleNamespace(Gpu=lambda model, **kw: types.SimpleNamespace(
        device="fake", seconds={"tokenise": 0.0, "card": 0.0}, chunks=0, embed=lambda texts: []))
    monkeypatch.setattr(index, "mp", fake_mp, raising=False)
    monkeypatch.setattr(index, "gpu", fake_gpu, raising=False)
    monkeypatch.setattr(index, "count", types.SimpleNamespace(bind_root=lambda r, o, names: r), raising=False)
    monkeypatch.setattr(index, "save", types.SimpleNamespace(Saver=FakeSaver), raising=False)
    monkeypatch.setattr(index, "file_chunks", lambda text: [(1, 1, text, "h1")], raising=False)
    real = Path.read_bytes

    def read_bytes(self):
        if self.name == "locked.py":
            raise PermissionError(13, "Permission denied", str(self))
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    a = types.SimpleNamespace(root=str(root), index=str(out), model="m", max_tokens=256, token_budget=4096, readers=2, meter=0, seconds=0)
    index.build(a)
    got = capsys.readouterr()
    assert FakeSaver.last.added == ["ok.py"]
    assert "locked.py" not in FakeSaver.last.removed, "a file that is only locked lost its old record"
    assert "could not read locked.py" in got.err
    assert "could not read 1 files" in got.out.strip().splitlines()[-1]


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
