try:
    import numpy  # noqa: F401  loaded before any patch of sys.modules: dropped from there, it cannot load twice in one process
except ImportError:
    numpy = None
import unittest

import direct_run

import argparse
import importlib.util
import sys
import threading
import types
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"
sys.path.insert(0, str(SCRIPTS))


class Server:
    server_address = ("127.0.0.1", 1)
    RequestHandlerClass = None

    def serve_forever(self):
        return None                       # as after /stop: the server has shut down

    def server_close(self):
        pass


def load_holder(monkeypatch):
    # Stand-ins for the sibling scripts, so no model, card or index is needed. Nothing is left in sys.modules.
    for name in ("count", "embed", "index", "meaning_packet", "reservation", "save"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    sys.modules["reservation"].Reservation = lambda index: types.SimpleNamespace(notes=[], release=lambda: None)
    spec = importlib.util.spec_from_file_location("holder_h102", SCRIPTS / "holder.py")
    h = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(h)
    return h


def test_h102_stop_exits_cleanly_when_notice_is_locked(tmp_path, monkeypatch, capsys):
    h = load_holder(monkeypatch)
    held = types.SimpleNamespace(
        files={}, hashes=[], load_seconds=0.0, device="cpu", lock=threading.RLock(),
        saver=types.SimpleNamespace(close=lambda: None), ram_mb=lambda: 0.0, status=lambda: {},
        stalled=lambda base, per_text: (0, 0), release_gpu=lambda idle: False)
    monkeypatch.setattr(h, "Held", lambda *args: held)
    monkeypatch.setattr(h, "listen", lambda port: Server())
    real_unlink = Path.unlink

    def unlink(self, missing_ok=False):   # Windows: another process has LIVE.json open without delete sharing
        if self.name == "LIVE.json":
            raise PermissionError(13, "The process cannot access the file because it is being used by another process")
        return real_unlink(self, missing_ok=missing_ok)
    monkeypatch.setattr(Path, "unlink", unlink)
    a = argparse.Namespace(root=str(tmp_path), index=str(tmp_path), model="m", count=None, port=0, reserve=False,
                           every=0, ram_mb=3000, gpu_idle=0, card_timeout=60)

    h.start(a)                            # must return normally (exit code 0), or keep starts the holder again

    out = capsys.readouterr().out
    assert (tmp_path / "LIVE.json").exists()
    assert "stopped: LIVE.json removed" not in out
    assert "LIVE.json could not be removed" in out


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
