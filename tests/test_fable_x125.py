try:
    import numpy  # noqa: F401  loaded before any patch of sys.modules: dropped from there, it cannot load twice in one process
except ImportError:
    numpy = None
import unittest

import direct_run

import errno
import importlib.util
from pathlib import Path
import sys
import types
import unittest.mock

scripts = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts"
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
        self.done, self.known, self.pending, self.seconds = {}, set(), set(), 0.0
        self.manifest = {"files": 0, "vectors": 0, "shards": []}
        self.files = []

    def remove_files(self, rels): pass
    def add(self, hashes, vectors, texts): pass
    def add_file(self, rec): self.files.append(rec["p"])
    def close(self): pass


class FakeGpu:
    def __init__(self, model, max_tokens, token_budget):
        self.device, self.seconds, self.chunks = "fake", {"tokenise": 0.0, "card": 0.0}, 0

    def embed(self, texts): return [[0.0]] * len(texts)


def test_x125_read_error_is_reported(tmp_path, monkeypatch, capsys):
    root, out = tmp_path / "root", tmp_path / "out"
    root.mkdir()
    out.mkdir()
    names = ("good.py", "blocked.py", "gone.py")
    for name in names:
        (root / name).write_text("x = 1\n", encoding="utf-8")
    real_read = Path.read_bytes

    def read_bytes(self):          # stands in for a POSIX shell past its open-file limit
        if self.name == "blocked.py":
            raise OSError(errno.EMFILE, "Too many open files")
        if self.name == "gone.py":
            raise FileNotFoundError(errno.ENOENT, "No such file or directory")
        return real_read(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    monkeypatch.setattr(index, "count", types.SimpleNamespace(bind_root=lambda r, o, pats: r), raising=False)
    monkeypatch.setattr(index, "save", types.SimpleNamespace(Saver=FakeSaver), raising=False)
    monkeypatch.setattr(index, "gpu", types.SimpleNamespace(Gpu=FakeGpu), raising=False)
    monkeypatch.setattr(index, "file_chunks", lambda text: [(1, 1, text, "h")], raising=False)
    monkeypatch.setattr(index, "mp", types.SimpleNamespace(
        CODE={".py"}, MAX_FILE_BYTES=10 ** 9,
        folder_packet=types.SimpleNamespace(scan=lambda r, **kw: ([(n, (root / n).stat().st_size) for n in names],)),
        code_packet=types.SimpleNamespace(decode=lambda data: (data.decode("utf-8"), None))), raising=False)
    index.build(types.SimpleNamespace(root=str(root), index=str(out), model="m", max_tokens=256, token_budget=4096,
                                      readers=2, meter=0, seconds=0))
    captured = capsys.readouterr()
    assert "finished" in captured.out
    assert "blocked.py" in captured.err and "Too many open files" in captured.err
    assert "gone.py" not in captured.err


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
