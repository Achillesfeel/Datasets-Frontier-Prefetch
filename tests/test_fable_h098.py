import unittest

import direct_run

import json
import os
import socket
import sys
import threading
import time
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import holder


def fake_held(*args):
    return types.SimpleNamespace(
        lock=threading.RLock(), saver=types.SimpleNamespace(close=lambda: None), load_seconds=0.0, files={}, hashes=[],
        device="cpu", asked=0, status=lambda: {"live": True}, ram_mb=lambda: 0.0, stalled=lambda base, per: (0, 0),
        refresh=lambda wait=True: {})


def post(n, path):
    """Read to the end of the connection: the holder closes it only after its note() has returned."""
    with socket.create_connection(("127.0.0.1", n["port"]), timeout=10) as s:
        s.sendall(f"POST {path} HTTP/1.0\r\nX-Token: {n['token']}\r\nContent-Length: 0\r\n\r\n".encode())
        while s.recv(65536):
            pass


def test_h098_two_holders_do_not_fight_over_the_notice(tmp_path, monkeypatch):
    monkeypatch.setattr(holder, "Held", fake_held)
    monkeypatch.setattr(holder.reservation, "Reservation", lambda i: types.SimpleNamespace(notes=[], release=lambda: None))
    racing, errors, real, live = [], [], holder.replace_file, tmp_path / "LIVE.json"

    def replace(tmp, dest):
        if racing:                                     # the second holder has written its tmp: the first one writes now
            post(racing.pop(), "/refresh")
        real(tmp, dest)
    monkeypatch.setattr(holder, "replace_file", replace)
    a = types.SimpleNamespace(root=str(tmp_path), index=str(tmp_path), model="m", count=None, every=0, ram_mb=3000,
                              port=0, gpu_idle=0, card_timeout=60, reserve=False)

    def run():
        try:
            holder.start(a)
        except Exception as exc:
            errors.append(repr(exc))

    def launch(old=None):
        t = threading.Thread(target=run, daemon=True)
        t.start()
        end = time.monotonic() + 20
        while time.monotonic() < end and not errors:
            try:
                n = json.loads(live.read_text(encoding="utf-8"))
                if n["token"] != old:
                    return t, n
            except (OSError, ValueError):
                pass
            time.sleep(0.01)
        raise AssertionError(f"the holder's notice was not published: {errors}")
    token = lambda: json.loads(live.read_text(encoding="utf-8"))["token"]
    left = tmp_path / "LIVE.json.dead.tmp"             # left by a holder killed long ago
    left.write_text("{}")
    os.utime(left, (1, 1))
    t1, one = launch()
    try:
        racing.append(one)
        t2, two = launch(one["token"])
        post(one, "/refresh")
        assert token() == two["token"], "the older holder took the notice back from a live one"
        post(two, "/stop")
        t2.join(10)
        live.write_text(json.dumps(two), encoding="utf-8")    # as if the second had been killed
        post(one, "/refresh")
        assert token() == one["token"]
        assert not list(tmp_path.glob("*.tmp"))
    finally:
        post(one, "/stop")
        t1.join(10)


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
