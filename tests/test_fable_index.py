"""Offline tests for index.py's build. The embedder is not needed for these, so a stand-in module takes its place."""
import importlib.util
from pathlib import Path
import sys
import threading
import types
import unittest
import unittest.mock

import direct_run

scripts = Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"
sys.path.insert(0, str(scripts))
stubs = {"embed": types.ModuleType("embed")}
if importlib.util.find_spec("numpy") is None:
    stubs["numpy"] = types.ModuleType("numpy")
else:
    import numpy  # noqa: F401  (loaded before the patch: undoing the patch would drop it, and numpy cannot load twice)
with unittest.mock.patch.dict(sys.modules, stubs):
    spec = importlib.util.spec_from_file_location("index", scripts / "index.py")
    index = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(index)


def test_f152_model_is_built_only_when_files_need_work(tmp_path, monkeypatch):
    root, out = tmp_path / "root", tmp_path / "index"
    root.mkdir()
    out.mkdir()
    (root / "a.py").write_text("x = 1\n", encoding="utf-8")
    st = (root / "a.py").stat()
    loads, closed, removed = [], [], []
    done = {"a.py": (st.st_size, st.st_mtime_ns), "gone.py": (1, 1)}

    class FakeGpu:
        def __init__(self, model, **kw):
            loads.append(model)
            self.device, self.chunks = "fake", 0
            self.seconds = {"tokenise": 0.0, "card": 0.0}

        def embed(self, texts):
            return [[0.0] for _ in texts]

    def fake_saver(*args):
        return types.SimpleNamespace(
            done=dict(done), known=set(), pending=set(), seconds=0.0,
            manifest={"files": 1, "vectors": 1, "shards": []},
            remove_files=lambda names: removed.append(set(names)),
            add=lambda *x: None, add_file=lambda x: None, close=lambda: closed.append(True))

    monkeypatch.setattr(index.gpu, "Gpu", FakeGpu, raising=False)
    monkeypatch.setattr(index.save, "Saver", fake_saver)
    monkeypatch.setattr(index.count, "bind_root", lambda *args: root)
    monkeypatch.setattr(index.mp.folder_packet, "scan", lambda r, **kw: ([("a.py", st.st_size)], []))
    monkeypatch.setattr(index.mp, "CODE", {".py"})
    a = types.SimpleNamespace(root=str(root), index=str(out), model="model", max_tokens=256,
                              token_budget=4096, readers=1, meter=60, seconds=0)
    index.build(a)
    assert loads == []
    assert removed == [{"gone.py"}] and closed == [True]
    done.clear()
    index.build(a)
    assert loads == ["model"]


def test_f154_stop_skips_queued_files(tmp_path, monkeypatch):
    """A stopped build does not read the rest of the submitted batch."""
    root, out = tmp_path / "src", tmp_path / "out"
    root.mkdir()
    out.mkdir()
    names = [f"f{i}.py" for i in range(40)]
    for name in names:
        (root / name).write_text("x = 1\n", encoding="utf-8")
    release, calls, let_go = threading.Event(), [], []

    def chunks(text):
        calls.append(text)
        if len(calls) > 1:
            let_go.append(release.wait(120))      # hold the second file until the build has stopped
        return []

    saver = types.SimpleNamespace(
        done={}, known=set(), pending=set(), seconds=0.0, manifest={"files": 1, "vectors": 0, "shards": []},
        remove_files=lambda gone: None,
        add_file=lambda row: (out / "STOP").write_text("", encoding="utf-8"),
        close=release.set)        # build calls close after it sets the stop event
    card = types.SimpleNamespace(device="none", chunks=0, seconds={"tokenise": 0.0, "card": 0.0})
    monkeypatch.setattr(index.gpu, "Gpu", lambda *a, **k: card, raising=False)
    monkeypatch.setattr(index.save, "Saver", lambda *a, **k: saver)
    monkeypatch.setattr(index.count, "bind_root", lambda *a, **k: root)
    monkeypatch.setattr(index.mp.folder_packet, "scan", lambda r, **kw: ([(n, (root / n).stat().st_size) for n in names],))
    monkeypatch.setattr(index.mp, "CODE", {".py"})
    monkeypatch.setattr(index, "file_chunks", chunks)
    before = set(threading.enumerate())
    index.build(types.SimpleNamespace(root=str(root), index=str(out), model="m", max_tokens=256,
                                      token_budget=4096, seconds=0, readers=1, meter=60))
    for thread in set(threading.enumerate()) - before:
        thread.join(20)
        assert not thread.is_alive()
    assert all(let_go), "the build did not stop in time, so the held file was let go: a slow machine, not the fault"
    assert len(calls) <= 2        # the finished file and at most the one in flight


def run_build(tmp_path, monkeypatch, readers, meter, chunker, names=("a.py",)):
    """Run build in a thread with a fake card and saver. Returns (what it raised, the saver, how many meter lines)."""
    for name in names:
        (tmp_path / name).write_text(f"# {name}\n", encoding="utf-8")
    out = tmp_path / "index"
    out.mkdir(exist_ok=True)
    card = types.SimpleNamespace(device="none", chunks=0, seconds={"tokenise": 0.0, "card": 0.0})
    monkeypatch.setattr(index.gpu, "Gpu", lambda *a, **k: card, raising=False)
    monkeypatch.setattr(index.count, "bind_root", lambda root, *a: root)
    monkeypatch.setattr(index.mp.folder_packet, "scan", lambda root, **kw: ([(name, len(name) + 3) for name in names],))
    lines = []
    monkeypatch.setattr(index.Meter, "line", lambda *a: lines.append(1) or "meter")
    saver = unittest.mock.Mock(done={}, known=set(), pending=set(), seconds=0.0,
                               manifest={"files": 0, "vectors": 0, "shards": []})
    monkeypatch.setattr(index.save, "Saver", lambda *a: saver)
    monkeypatch.setattr(index, "file_chunks", chunker)
    args = types.SimpleNamespace(root=str(tmp_path), index=str(out), model="m", seconds=0, max_tokens=256,
                                 token_budget=4096, readers=readers, meter=meter)
    errors = []

    def target():
        try:
            index.build(args)
        except (Exception, SystemExit) as exc:
            errors.append(exc)

    t = threading.Thread(target=target, daemon=True)
    t.start()
    t.join(10)
    assert not t.is_alive(), "build hung after the reader thread failed"
    saver.close.assert_called_once_with()
    return errors, saver, len(lines)


def test_f155_reader_failure_ends_build(tmp_path, monkeypatch):
    """One bad file: the rest is indexed, then exit 1 names it. The other F155 cases are in test_review_prefetch_tests_fable_h153_62.py."""
    def chunker(text):
        if "a.py" in text:
            raise RuntimeError("bad chunk")
        return []

    errors, saver, _ = run_build(tmp_path, monkeypatch, 2, 60, chunker, names=("a.py", "b.py", "c.py"))
    assert len(errors) == 1 and isinstance(errors[0], SystemExit) and "bad chunk" in str(errors[0])
    assert str(errors[0]).startswith("1 file(s)")
    assert [call.args[0]["p"] for call in saver.add_file.call_args_list] == ["b.py", "c.py"]      # the good files after it


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
