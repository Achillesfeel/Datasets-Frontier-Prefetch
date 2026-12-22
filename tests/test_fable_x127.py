"""X127: a file name that is not UTF-8 must not abort the build. Everything but index.py is a stand-in."""

try:
    import numpy  # noqa: F401  loaded before any patch of sys.modules: dropped from there, it cannot load twice in one process
except ImportError:
    numpy = None
import unittest

import direct_run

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


def test_x127_surrogate_file_name_is_embedded(tmp_path, monkeypatch):
    rel = "caf\udce9.py"                 # what Linux hands Python for the file name b'caf\xe9.py'
    real = tmp_path / "real.py"
    real.write_bytes(b"x = 1\n")
    out = tmp_path / "idx"
    out.mkdir()
    embedded, files = [], []

    class Root:                          # stands for the tree, so the disk here need not accept such a name
        def __truediv__(self, other):
            return real

    class Gpu:
        device, chunks = "stub", 0

        def __init__(self, *args, **kw):
            self.seconds = {"tokenise": 0.0, "card": 0.0}

        def embed(self, texts):          # a tokeniser needs valid UTF-8, as this does
            embedded.extend(t.encode("utf-8") for t in texts)
            return [[0.0]] * len(texts)

    saver = types.SimpleNamespace(seconds=0.0, done={}, known=set(), pending=set(),
                                  manifest={"files": 0, "vectors": 0, "shards": []},
                                  remove_files=lambda gone: None, add=lambda h, v, t: None,
                                  add_file=lambda rec: files.append(rec["p"]), close=lambda: None)
    monkeypatch.setattr(index, "gpu", types.SimpleNamespace(Gpu=Gpu), raising=False)
    monkeypatch.setattr(index, "save", types.SimpleNamespace(Saver=lambda *args: saver), raising=False)
    monkeypatch.setattr(index, "count", types.SimpleNamespace(bind_root=lambda root, out, names: Root()), raising=False)
    monkeypatch.setattr(index, "mp", types.SimpleNamespace(
        CODE={".py"}, MAX_FILE_BYTES=10 ** 6,
        folder_packet=types.SimpleNamespace(scan=lambda root, **kw: ([(rel, 6)],)),
        code_packet=types.SimpleNamespace(decode=lambda data: (data.decode("utf-8"),))), raising=False)
    monkeypatch.setattr(index, "file_chunks", lambda text: [(1, 1, text, "h1")], raising=False)
    monkeypatch.setattr(index, "to_do", lambda root, texts, done: [r for r, _ in texts])
    a = types.SimpleNamespace(root=str(tmp_path), index=str(out), model="m", max_tokens=256,
                              token_budget=4096, readers=1, seconds=0, meter=0)
    index.build(a)                       # before the fix: UnicodeEncodeError from embed()
    assert files == [rel]                # the index still records the real name
    assert embedded == [b"caf?.py\nx = 1\n"]


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
