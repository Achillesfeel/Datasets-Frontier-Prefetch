"""The last round: an index is never emptied by a drive that is not there, and a busy or failing graphics card is noticed."""
import json
import os
import subprocess
import sys
import time
import types
import unittest
from pathlib import Path

import direct_run

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import index  # noqa: E402
import meaning_packet as mp  # noqa: E402


def built(tmp_path, monkeypatch):
    """A project of two files, indexed with a stand-in for the model."""
    import numpy as np
    root, out = tmp_path / "project", tmp_path / "index"
    root.mkdir()
    for name in ("a.py", "b.py"):
        (root / name).write_text(f"def {name[0]}():\n    return 1\n", encoding="utf-8")

    class Gpu:
        def __init__(self, *_, **__):
            self.device, self.seconds, self.chunks, self.tokens = "cpu", {"tokenise": 0.0, "card": 0.0}, 0, 0

        def embed(self, texts):
            self.chunks += len(texts)
            return np.ones((len(texts), 4), dtype=np.float16)
    monkeypatch.setattr(index.gpu, "Gpu", Gpu)
    monkeypatch.setattr(sys, "argv", ["index.py", "build", str(root), str(out), "--model", "stand-in", "--meter", "0"])
    index.main()
    return root, out


def test_a_project_that_reads_as_empty_does_not_empty_its_index(tmp_path, monkeypatch, capsys):
    root, out = built(tmp_path, monkeypatch)
    before = (out / "files.jsonl").read_bytes()
    for name in ("a.py", "b.py"):
        (root / name).unlink()                                 # as a drive that is not plugged in looks
    try:
        code = index.main()
    except SystemExit as stopped:
        code = stopped.code
    assert code == index.UNSEEN_EXIT and (out / "files.jsonl").read_bytes() == before
    said = capsys.readouterr().err
    assert "no text files" in said and "Nothing was removed" in said


def test_deleting_some_files_still_updates_the_index(tmp_path, monkeypatch):
    root, out = built(tmp_path, monkeypatch)
    (root / "a.py").unlink()
    index.main()
    rows = [json.loads(line) for line in (out / "files.jsonl").read_text(encoding="utf-8").splitlines()]
    assert {"p": "a.py", "deleted": True}.items() <= rows[-1].items()


def test_a_live_index_is_not_emptied_either(tmp_path):
    from test_holder_refresh import bare
    h = bare(str(tmp_path))
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    h.embed = lambda texts: __import__("numpy").ones((len(texts), 4), dtype="float32")
    h.refresh()
    assert "a.py" in h.files
    (tmp_path / "a.py").unlink()
    try:
        h.refresh()
    except OSError as exc:
        assert "no text files" in str(exc) and "a.py" in h.files
    else:
        raise AssertionError("the index was emptied")


# ---- the graphics card ---------------------------------------------------------------------------------------------

timed_and_asked = []                                           # the questions to the card, one list for each card()


def card(tmp_path, monkeypatch, busy=0, speeds=None, saved=None):
    """A machine with one card, a model folder and a card that is `busy` per cent busy. Returns what was timed."""
    timed = []
    monkeypatch.setitem(sys.modules, "onnxruntime", types.SimpleNamespace(__version__="1"))
    monkeypatch.setattr(mp, "choice_files", lambda given: [tmp_path / mp.CHOICE_FILE])
    monkeypatch.setattr(mp, "devices", lambda: ["cpu", "dml:0"])
    monkeypatch.setattr(mp, "time_device", lambda given, d, pool: timed.append(d) or (speeds or {"cpu": 10.0, "dml:0": 90.0}).get(d))
    asked = []
    monkeypatch.setattr(mp, "card_load", lambda: asked.append(1) or busy)
    monkeypatch.setattr(mp, "load_seen", None)
    monkeypatch.delenv("PREFETCH_DEVICE", raising=False)
    timed_and_asked.append(asked)
    if saved:
        (tmp_path / mp.CHOICE_FILE).write_text(json.dumps({"runtime": "1", "devices": ["cpu", "dml:0"], **saved}), encoding="utf-8")
    return timed


def test_a_busy_card_is_left_alone_and_the_run_says_so(tmp_path, monkeypatch, capsys):
    timed = card(tmp_path, monkeypatch, busy=85, saved={"fastest": "dml:0"})
    assert mp.fastest("m", "cls")[0] == "cpu" and not timed
    said = capsys.readouterr().err
    assert "85% busy" in said and "PREFETCH_DEVICE=dml:0" in said
    assert json.loads((tmp_path / mp.CHOICE_FILE).read_text(encoding="utf-8"))["fastest"] == "dml:0"   # for this run only


def test_the_users_own_setting_wins_both_ways(tmp_path, monkeypatch, capsys):
    card(tmp_path, monkeypatch, busy=85, saved={"fastest": "dml:0"})
    monkeypatch.setenv("PREFETCH_DEVICE", "dml:0")
    assert mp.fastest("m", "cls")[0] == "dml:0"
    card(tmp_path, monkeypatch, busy=0, saved={"fastest": "dml:0"})
    monkeypatch.setenv("PREFETCH_DEVICE", "cpu")
    assert mp.fastest("m", "cls")[0] == "cpu" and not timed_and_asked[-1]
    assert capsys.readouterr().err == ""


def test_a_quiet_card_is_used(tmp_path, monkeypatch, capsys):
    for busy in (0, None):                                     # None: this machine cannot say
        card(tmp_path, monkeypatch, busy=busy, saved={"fastest": "dml:0"})
        assert mp.fastest("m", "cls")[0] == "dml:0"
    assert capsys.readouterr().err == ""


def test_a_busy_card_is_not_timed_and_remembered_as_slow(tmp_path, monkeypatch):
    timed = card(tmp_path, monkeypatch, busy=85)
    assert mp.fastest("m", "cls")[0] == "cpu"
    assert not timed and not (tmp_path / mp.CHOICE_FILE).exists()


def test_the_row_of_a_packet_says_the_card_was_busy(tmp_path, monkeypatch, capsys):
    card(tmp_path, monkeypatch, busy=85, saved={"fastest": "dml:0"})
    monkeypatch.setattr(mp, "missing_parts", lambda given: [])
    monkeypatch.setattr(mp, "Embedder", lambda given, device, batch, pool: types.SimpleNamespace(device=device, fell_back=False))
    embedders, note = mp.load_models([("m", "cls"), ("m2", "cls")])
    assert [e.device for e in embedders] == ["cpu", "cpu"] and note.count("85% busy") == 1
    assert len(timed_and_asked[-1]) == 1                       # two models, one question to the card
    embedders, note = mp.load_models([("m", "cls")], "dml:0")  # named: the user has decided
    assert embedders[0].device == "dml:0" and note == ""


def test_one_reading_is_not_enough_to_call_a_card_busy(monkeypatch):
    readings = iter(["70\n", "3\n", "70\n"])
    monkeypatch.setattr(mp.time, "sleep", lambda s: None)
    monkeypatch.setattr(mp.subprocess, "run", lambda *a, **k: types.SimpleNamespace(returncode=0, stdout=next(readings)))
    assert mp.card_load() == 3
    monkeypatch.setattr(mp.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError()))
    assert mp.card_load() is None


def test_a_card_that_failed_once_is_tried_again_the_next_day(tmp_path, monkeypatch):
    timed = card(tmp_path, monkeypatch, saved={"fastest": "cpu", "chunks_per_second": {"cpu": 10.0}})
    assert mp.fastest("m", "cls")[0] == "cpu" and not timed    # not on every run
    old = time.time() - 90_000
    os.utime(tmp_path / mp.CHOICE_FILE, (old, old))
    assert mp.fastest("m", "cls")[0] == "dml:0" and "dml:0" in timed


def test_a_processor_that_really_is_faster_is_not_timed_again(tmp_path, monkeypatch):
    timed = card(tmp_path, monkeypatch, saved={"fastest": "cpu", "chunks_per_second": {"cpu": 90.0, "dml:0": 10.0}})
    old = time.time() - 90_000
    os.utime(tmp_path / mp.CHOICE_FILE, (old, old))
    assert mp.fastest("m", "cls")[0] == "cpu" and not timed


def test_a_holder_chooses_again_each_time_it_loads_the_model(monkeypatch):
    import threading
    import holder
    asked = []
    h = holder.Held.__new__(holder.Held)
    h.gpu_lock, h.gpu, h.device, h.model, h.max_tokens, h.gpu_load_seconds = threading.Lock(), None, "cpu", "m", 256, []
    monkeypatch.setattr(holder.gpu, "Gpu", lambda model, device, **k: asked.append(device) or types.SimpleNamespace(device="dml:0", embed=lambda t: t))
    h.embed(["x"])
    assert asked == ["auto"] and h.device == "dml:0"           # it started on the processor while a game was on


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
