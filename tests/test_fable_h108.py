"""H108: a Ctrl-C while a chunk is being buffered must not leave a hash without its text."""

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


class CtrlC(str):
    def __format__(self, spec):        # Ctrl-C lands while this chunk's text is being built
        raise KeyboardInterrupt


def test_h108_ctrl_c_keeps_hashes_and_texts_paired(tmp_path, monkeypatch):
    root, out = tmp_path / "root", tmp_path / "out"
    root.mkdir()
    out.mkdir()
    (root / "a.py").write_text("x = 1\n", encoding="utf-8")
    added = []
    saver = types.SimpleNamespace(
        done={}, known=set(), pending=set(), seconds=0.0, manifest={"files": 0, "vectors": 0, "shards": []},
        remove_files=lambda gone: None, add_file=lambda rec: None, close=lambda: None,
        add=lambda hashes, vectors, texts: added.append((list(hashes), list(vectors), list(texts))))
    card = types.SimpleNamespace(device="fake", seconds={"tokenise": 0.0, "card": 0.0}, chunks=0,
                                 embed=lambda texts: [[0.0]] * len(texts))
    monkeypatch.setattr(index, "save", types.SimpleNamespace(Saver=lambda o, model, max_tokens: saver))
    monkeypatch.setattr(index, "gpu", types.SimpleNamespace(Gpu=lambda model, max_tokens, token_budget: card))
    monkeypatch.setattr(index, "count", types.SimpleNamespace(bind_root=lambda r, o, names: Path(r)))
    monkeypatch.setattr(index, "mp", types.SimpleNamespace(
        CODE={".py"}, MAX_FILE_BYTES=10 ** 9,
        folder_packet=types.SimpleNamespace(scan=lambda r, **kw: ([("a.py", 6)],)),
        code_packet=types.SimpleNamespace(decode=lambda data: (data.decode("utf-8"),))))
    monkeypatch.setattr(index, "file_chunks", lambda text: [(1, 1, "ok", "h1"), (2, 2, CtrlC("bad"), "h2")])
    a = types.SimpleNamespace(root=str(root), index=str(out), model="m", max_tokens=256, token_budget=4096,
                              readers=1, meter=0, seconds=0)
    index.build(a)
    assert added, "the chunk buffered before Ctrl-C must still be saved"
    for hashes, vectors, texts in added:
        assert len(hashes) == len(vectors) == len(texts)
    assert added == [(["h1"], [[0.0]], ["a.py\nok"])]


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
