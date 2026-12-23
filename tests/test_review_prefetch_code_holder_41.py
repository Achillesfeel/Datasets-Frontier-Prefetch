"""C494: the stop line must not say LIVE.json was removed when it was left for another holder or was already gone.
C495: check_start must not refuse the same model because of how its folder was written (`.`, a full path, letter case)."""

try:
    import numpy  # noqa: F401  loaded before any patch of sys.modules: dropped from there, it cannot load twice in one process
except ImportError:
    numpy = None
import unittest

import direct_run

import argparse
import importlib.util
import json
import os
import sys
import threading
import types
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"


def load_holder(monkeypatch):
    # Stand-ins for the sibling scripts, so no model, card or index is needed. Nothing is left in sys.modules.
    for name in ("count", "embed", "index", "meaning_packet", "reservation", "save"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    monkeypatch.setattr(sys, "path", list(sys.path))
    sys.modules["reservation"].Reservation = lambda index: types.SimpleNamespace(notes=[], release=lambda: None)
    sys.modules["count"].bind_root = lambda *args, **kwargs: None
    spec = importlib.util.spec_from_file_location("holder_review_41", SCRIPTS / "holder.py")
    h = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(h)
    return h


def stop_with(tmp_path, monkeypatch, capsys, while_serving):
    """Run start() with a server that ends at once, as after /stop; while_serving(live) runs where requests would."""
    h = load_holder(monkeypatch)
    live = tmp_path / "LIVE.json"

    class Server:
        server_address = ("127.0.0.1", 1)
        RequestHandlerClass = None

        def serve_forever(self):
            assert json.loads(live.read_text(encoding="utf-8"))["token"]      # the holder's own notice was there
            while_serving(live)

        def server_close(self):
            pass

    held = types.SimpleNamespace(
        files={}, hashes=[], load_seconds=0.0, device="cpu", lock=threading.RLock(),
        saver=types.SimpleNamespace(close=lambda: None), ram_mb=lambda: 0.0, status=lambda: {},
        stalled=lambda base, per_text: (0, 0), release_gpu=lambda idle: False)
    monkeypatch.setattr(h, "Held", lambda *args: held)
    monkeypatch.setattr(h, "listen", lambda port: Server())
    a = argparse.Namespace(root=str(tmp_path), index=str(tmp_path), model="m", count=None, port=0, reserve=False,
                           every=0, ram_mb=3000, gpu_idle=0, card_timeout=60)
    h.start(a)
    return live, capsys.readouterr().out


def test_c494_stop_does_not_say_removed_for_another_holders_notice(tmp_path, monkeypatch, capsys):
    other = json.dumps({"token": "a newer holder", "port": 1})
    live, out = stop_with(tmp_path, monkeypatch, capsys, lambda live: live.write_text(other, encoding="utf-8"))
    assert live.read_text(encoding="utf-8") == other                          # left in place, as before
    print("PROOF_REACHED", flush=True)
    assert "LIVE.json removed" not in out, out
    assert "stopped: LIVE.json left (another holder's)" in out, out


def test_c494_stop_does_not_say_removed_when_the_notice_was_already_gone(tmp_path, monkeypatch, capsys):
    live, out = stop_with(tmp_path, monkeypatch, capsys, lambda live: live.unlink())
    assert not live.exists()
    print("PROOF_REACHED", flush=True)
    assert "LIVE.json removed" not in out, out
    assert "stopped: LIVE.json already gone" in out, out


def test_c494_stop_still_says_removed_for_its_own_notice(tmp_path, monkeypatch, capsys):
    live, out = stop_with(tmp_path, monkeypatch, capsys, lambda live: None)
    assert not live.exists()
    assert "stopped: LIVE.json removed" in out, out


def refusal(tmp_path, monkeypatch, capsys, made_with, model, folder="bge-small"):
    """What check_start says against a manifest made with `made_with`; '' when the holder may start."""
    h = load_holder(monkeypatch)
    index = tmp_path / "index"
    index.mkdir(parents=True)
    (tmp_path / "models" / folder).mkdir(parents=True)
    (index / "manifest.json").write_text(json.dumps({"max_tokens": 512, "shards": [], "model": made_with}), encoding="utf-8")
    monkeypatch.chdir(tmp_path / "models" / folder)
    a = argparse.Namespace(root=str(tmp_path), index=str(index), model=model, count=None, port=0)
    try:
        h.check_start(a)
    except SystemExit as stop:
        assert stop.code == h.CANNOT_START
        return capsys.readouterr().err
    return ""


def test_c495_model_given_as_dot_from_inside_its_folder_is_the_same_model(tmp_path, monkeypatch, capsys):
    said = refusal(tmp_path, monkeypatch, capsys, "bge-small", ".")
    print("PROOF_REACHED", flush=True)
    assert said == ""


def test_c495_model_given_as_dot_dot_from_a_folder_inside_it_is_the_same_model(tmp_path, monkeypatch, capsys):
    (tmp_path / "models" / "bge-small" / "onnx").mkdir(parents=True)
    h = load_holder(monkeypatch)
    index = tmp_path / "index"
    index.mkdir()
    (index / "manifest.json").write_text(json.dumps({"max_tokens": 512, "shards": [], "model": "bge-small"}), encoding="utf-8")
    monkeypatch.chdir(tmp_path / "models" / "bge-small" / "onnx")
    a = argparse.Namespace(root=str(tmp_path), index=str(index), model="..", count=None, port=0)
    try:
        h.check_start(a)
        said = ""
    except SystemExit:
        said = capsys.readouterr().err
    print("PROOF_REACHED", flush=True)
    assert said == ""


def test_c495_folder_name_differing_only_in_case_is_the_same_model_on_windows(tmp_path, monkeypatch, capsys):
    if os.name != "nt":
        raise unittest.SkipTest("folder names differ by case off Windows")
    said = refusal(tmp_path, monkeypatch, capsys, "BGE-Small", str(tmp_path / "models" / "bge-small"))
    print("PROOF_REACHED", flush=True)
    assert said == ""


def test_c495_manifest_with_a_windows_path_names_the_same_model(tmp_path, monkeypatch, capsys):
    # Red only off Windows, where a backslash path is one whole name; here it guards the fix.
    assert refusal(tmp_path, monkeypatch, capsys, "C:\\models\\bge-small", str(tmp_path / "models" / "bge-small")) == ""


def test_c495_index_made_with_dot_still_starts_with_dot(tmp_path, monkeypatch, capsys):
    # index.py wrote Path('.').name, an empty name; the holder given the same `.` reads the same empty name.
    assert refusal(tmp_path, monkeypatch, capsys, "", ".") == ""


def test_c495_index_made_with_dot_dot_still_starts_with_dot_dot(tmp_path, monkeypatch, capsys):
    # index.py wrote Path('..').name, which is `..`: started the same way, it is the same model as it always was.
    said = refusal(tmp_path, monkeypatch, capsys, "..", "..")
    print("PROOF_REACHED", flush=True)
    assert said == ""


def test_c495_index_made_with_dot_still_refuses_a_model_with_a_name(tmp_path, monkeypatch, capsys):
    # An empty name in the manifest is no leave to start with any model.
    said = refusal(tmp_path, monkeypatch, capsys, "", str(tmp_path / "models" / "bge-small"))
    print("PROOF_REACHED", flush=True)
    assert "the index was made with another model" in said


def test_c495_folder_name_ending_in_a_dot_still_matches_its_manifest_on_windows(tmp_path, monkeypatch, capsys):
    if os.name != "nt":
        raise unittest.SkipTest("only Windows drops a trailing dot from a path")
    said = refusal(tmp_path, monkeypatch, capsys, "bge-small.", str(tmp_path / "models" / "bge-small") + ".")
    print("PROOF_REACHED", flush=True)
    assert said == ""


def test_c495_folder_name_with_a_backslash_or_colon_still_matches_its_manifest_off_windows(tmp_path, monkeypatch, capsys):
    if os.name == "nt":
        raise unittest.SkipTest("Windows allows neither in a folder name")
    for folder in ("bge\\small", "x:bge"):
        base = tmp_path / folder.replace("\\", "-").replace(":", "-")
        said = refusal(base, monkeypatch, capsys, folder, str(base / "models" / folder), folder=folder)    # refusal() stands in that folder
        assert said == "", said


def test_c495_another_model_is_still_refused(tmp_path, monkeypatch, capsys):
    said = refusal(tmp_path, monkeypatch, capsys, "e5-large", ".")
    assert "the index was made with another model: e5-large" in said


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
