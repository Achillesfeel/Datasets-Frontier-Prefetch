"""F153: a folder the scan could not list must not be pruned from the index as if it were deleted."""

try:
    import numpy  # noqa: F401  loaded before any patch of sys.modules: dropped from there, it cannot load twice in one process
except ImportError:
    numpy = None
import unittest

import direct_run

import importlib.util
import os
from pathlib import Path
import sys
import types
import unittest.mock

scripts = Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"
sys.path.insert(0, str(scripts))
stubs = {"embed": types.ModuleType("embed")}
if importlib.util.find_spec("numpy") is None:
    stubs["numpy"] = types.ModuleType("numpy")
with unittest.mock.patch.dict(sys.modules, stubs):
    spec = importlib.util.spec_from_file_location("index", scripts / "index.py")
    index = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(index)


def test_f153_unlistable_folder_refuses_build(tmp_path, monkeypatch, capsys):
    root, out = tmp_path / "tree", tmp_path / "idx"
    (root / "shared").mkdir(parents=True)
    out.mkdir()
    (root / "shared" / "a.py").write_text("x = 1\n", encoding="utf-8")
    removed = set()

    class FakeSaver:
        def __init__(self, *args, **kwargs):
            self.done = {"shared/a.py": (6, 1)}
            self.known, self.pending, self.seconds = set(), set(), 0.0
            self.manifest = {"files": 1, "vectors": 0, "shards": []}

        def remove_files(self, rels):
            removed.update(rels)

        def close(self):
            pass

    real_scandir, hits = os.scandir, []

    def flaky_scandir(path="."):
        # The share drops for one listing only: the real scan sees the error, a later re-probe would not.
        if os.path.basename(os.fspath(path)) == "shared" and not hits:
            hits.append(1)
            raise PermissionError(13, "denied", os.fspath(path))
        return real_scandir(path)

    monkeypatch.setattr(index.count, "bind_root", lambda r, o, names: r)
    monkeypatch.setattr(index.save, "Saver", FakeSaver)
    monkeypatch.setattr(os, "scandir", flaky_scandir)
    a = types.SimpleNamespace(root=str(root), index=str(out), model="m", max_tokens=256, token_budget=4096,
                              seconds=0, readers=1, meter=0)
    code = None
    try:
        index.build(a)
    except SystemExit as exc:
        code = exc.code
    assert hits, "the scan never listed the folder, so the test proved nothing"
    assert removed == set(), "a record for a file that still exists was pruned"
    assert code == 3
    assert "shared" in capsys.readouterr().err


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
