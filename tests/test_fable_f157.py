try:
    import numpy  # noqa: F401  loaded before any patch of sys.modules: dropped from there, it cannot load twice in one process
except ImportError:
    numpy = None
import unittest

import direct_run

import importlib.util
from pathlib import Path
import sys
import threading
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


def build_runner(tmp_path, monkeypatch):
    """A build over three small files with a stand-in card and saver. Returns (run, names, index folder)."""
    out, names, added = tmp_path / "index", ["good.py", "bad.py", "last.py"], []
    out.mkdir()
    for name in names:
        (tmp_path / name).write_text(name, encoding="utf-8")
    card = types.SimpleNamespace(device="none", seconds={"tokenise": 0.0, "card": 0.0}, chunks=0)
    saver = types.SimpleNamespace(
        done={}, known=set(), pending=set(), seconds=0.0, manifest={"files": 0, "vectors": 0, "shards": []},
        remove_files=lambda gone: None, add_file=lambda row: added.append(row["p"]), close=lambda: None)
    monkeypatch.setattr(index.gpu, "Gpu", lambda *a, **k: card, raising=False)
    monkeypatch.setattr(index.save, "Saver", lambda *a, **k: saver)
    monkeypatch.setattr(index.count, "bind_root", lambda *a, **k: tmp_path)
    monkeypatch.setattr(index.mp.folder_packet, "scan", lambda r, **kw: ([(n, len(n)) for n in names], []))

    def run(step, seconds=0):
        held, error = threading.Event(), None         # held is set only after build has returned
        added.clear()
        monkeypatch.setattr(index, "file_chunks", lambda text: step(text, held) or [])
        try:
            index.build(types.SimpleNamespace(root=str(tmp_path), index=str(out), model="m", max_tokens=256,
                                              token_budget=4096, readers=1, seconds=seconds, meter=0))
        except (ValueError, SystemExit) as exc:
            error = "cannot cut" if "cannot cut" in str(exc) else str(exc)
        held.set()
        return list(added), error
    return run, names, out


def test_f157_build_ends_at_its_seconds_limit_while_starved(tmp_path, monkeypatch, capsys):
    run, names, out = build_runner(tmp_path, monkeypatch)
    assert run(lambda text, held: held.wait(3) and None, seconds=0.2) == ([], None)
    assert capsys.readouterr().out.count("limited by") == 1


def test_f157_build_stops_while_starved_and_next_build_carries_on(tmp_path, monkeypatch):
    run, names, out = build_runner(tmp_path, monkeypatch)

    def stop_late(text, held):
        held.wait(0.3)                                # build is waiting on the empty queue by now
        (out / "STOP").touch()
        held.wait(3)

    assert run(stop_late) == ([], None)
    assert run(lambda text, held: None) == (names, None)


def test_f157_file_that_cannot_be_cut_is_named_and_the_rest_are_kept(tmp_path, monkeypatch, capsys):
    run, names, out = build_runner(tmp_path, monkeypatch)

    def cut_fails(text, held):
        if text == "bad.py":
            raise ValueError("cannot cut")

    assert run(cut_fails) == (["good.py", "last.py"], "cannot cut")
    assert "bad.py" in capsys.readouterr().err


def test_f157_readers_0_is_refused_before_any_build(monkeypatch, capsys):
    ran = []
    monkeypatch.setattr(index, "build", lambda a: ran.append("build ran"))
    monkeypatch.setattr(sys, "argv", ["index.py", "build", "r", "i", "--model", "m", "--readers", "0"])
    try:
        index.main()
        code = None
    except SystemExit as exc:
        code = exc.code
    assert (code, ran) == (2, [])


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
