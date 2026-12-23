import unittest

import direct_run

import argparse
import http.client
import json
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import holder  # noqa: E402


class FakeSaver:
    def __init__(self):
        self.removed = []
        self.rows = []

    def remove_files(self, rels):
        self.removed.extend(rels)

    def close(self):
        pass


def bare_held(root):
    held = holder.Held.__new__(holder.Held)
    held.root = root
    held.lock = threading.RLock()
    held.refresh_lock = threading.Lock()
    held.refreshing = False
    held.files, held.where, held.small = {}, {}, {}
    held.saver = FakeSaver()
    return held


def test_missing_root_keeps_the_index_even_if_the_walk_counts_nothing(tmp_path, monkeypatch):
    held = bare_held(tmp_path / "unmounted")
    held.files = {"a.py": {"p": "a.py", "s": 1, "m": 1, "c": []}}
    monkeypatch.setattr(holder.count, "walk", lambda *args, **kwargs: iter(()))
    with pytest.raises(OSError, match="the index is kept as it was"):
        held.refresh()
    assert list(held.files) == ["a.py"]
    assert held.saver.removed == []


def test_skip_folder_with_a_capital_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(holder.mp.folder_packet.packet, "SKIP_FOLDERS", {"Pods", "venv"})
    for folder in ("Pods", "Venv", "src"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "x.py").write_text("x = 1\n", encoding="utf-8")
    held = bare_held(tmp_path)
    assert held.readable("src/x.py")
    assert not held.readable("Venv/x.py")
    assert not held.readable("Pods/x.py")


class FakeHeld:
    def __init__(self, *args):
        self.load_seconds = 0.0
        self.files, self.hashes = {}, []
        self.device = "cpu"
        self.gpu_load_seconds = []
        self.asked = 0
        self.lock = threading.RLock()
        self.saver = FakeSaver()

    def status(self):
        return {"live": True}

    def ram_mb(self):
        return 0.0

    def stalled(self, base, per_text):
        return 0, 0

    def release_gpu(self, idle):
        return False


class FakeReservation:
    def __init__(self, *args):
        self.notes = []

    def release(self):
        pass


def wait_for_notice(path):
    end = time.monotonic() + 15
    while time.monotonic() < end:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            time.sleep(0.02)
    raise AssertionError("LIVE.json was not written")


@pytest.mark.parametrize("notice_is", ["unreadable", "another holder's", "its own"])
def test_stop_removes_only_a_notice_it_can_tell_is_its_own(tmp_path, monkeypatch, capsys, notice_is):
    unreadable = notice_is == "unreadable"
    monkeypatch.setattr(holder, "Held", FakeHeld)
    monkeypatch.setattr(holder.reservation, "Reservation", FakeReservation)
    index = tmp_path / "index"
    index.mkdir()
    live = index / "LIVE.json"
    args = argparse.Namespace(root=str(tmp_path), index=str(index), model="model", count=None, every=0,
                              ram_mb=3000, port=0, gpu_idle=0, card_timeout=60, reserve=False)
    thread = threading.Thread(target=holder.start, args=(args,), daemon=True)
    thread.start()
    notice = wait_for_notice(live)

    other = json.dumps({"token": "another holder", "port": 1})
    if notice_is != "its own":
        live.write_text(other, encoding="utf-8")
    if unreadable:
        real = Path.read_text

        def read_text(self, *a, **k):
            if self.name == "LIVE.json":
                raise PermissionError("in use by another process")
            return real(self, *a, **k)

        monkeypatch.setattr(Path, "read_text", read_text)

    conn = http.client.HTTPConnection("127.0.0.1", notice["port"], timeout=10)
    try:
        conn.request("POST", "/stop", body=b"{}", headers={"X-Token": notice["token"]})
        reply = conn.getresponse()
        assert reply.status == 200
        reply.read()
    finally:
        conn.close()
    thread.join(timeout=15)
    assert not thread.is_alive()

    printed = capsys.readouterr().out
    if unreadable:
        assert live.exists()
        assert live.read_bytes().decode("utf-8") == other
        assert "LIVE.json could not be removed" in printed
        assert "stopped: LIVE.json removed" not in printed
    elif notice_is == "another holder's":                # readable, so only the token says whose it is
        assert live.exists()
        assert live.read_bytes().decode("utf-8") == other
    else:
        assert not live.exists()
        assert "stopped: LIVE.json removed" in printed


if __name__ == "__main__":        # it uses pytest's own marks or fixtures
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
