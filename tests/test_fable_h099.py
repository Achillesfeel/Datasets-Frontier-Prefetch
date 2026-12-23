import unittest

import direct_run

import argparse
import http.client
import json
import sys
import threading
import time
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import holder


class FakeHeld:
    def __init__(self, *args):
        self.lock = threading.RLock()
        self.saver = types.SimpleNamespace(close=lambda: None)
        self.files, self.hashes, self.device = {}, [], "cpu"
        self.load_seconds, self.asked = 0.0, 0

    def ram_mb(self):
        return 0.0

    def status(self):
        return {"live": True}

    def stalled(self, base, per_text):
        return 0, 0

    def release_gpu(self, idle):
        return False


def post(info, path, body):
    conn = http.client.HTTPConnection("127.0.0.1", info["port"], timeout=30)
    try:
        conn.request("POST", path, body=body, headers={"X-Token": info["token"]})
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read())
    finally:
        conn.close()


def test_h099_too_large_batch_gets_400(tmp_path, monkeypatch):
    monkeypatch.setattr(holder, "Held", FakeHeld)
    res = types.SimpleNamespace(notes=[], release=lambda: None)
    monkeypatch.setattr(holder, "reservation", types.SimpleNamespace(Reservation=lambda index: res))
    monkeypatch.setattr(holder.mp, "BATCH_BYTES", 1000)
    a = argparse.Namespace(root=str(tmp_path), index=str(tmp_path), model="m", count=None, every=0, ram_mb=3000,
                           port=0, gpu_idle=0, card_timeout=60, reserve=False)
    errors = []

    def run():
        try:
            holder.start(a)
        except BaseException as exc:          # shown below: without it the failure reads as a missing file
            errors.append(repr(exc))

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    live = tmp_path / "LIVE.json"
    for _ in range(200):
        if live.exists() or errors:
            break
        time.sleep(0.05)
    assert live.exists(), f"the holder's notice was not published: {errors}"
    info = json.loads(live.read_text(encoding="utf-8"))
    try:
        try:
            status, reply = post(info, "/chunks-many", b" " * 16_000_000)
        except OSError as exc:
            pytest.fail(f"the connection was reset before the 400 could be read: {exc!r}")
        assert status == 400
        assert "the batch is too large" in reply["error"]
    finally:
        post(info, "/stop", b"")
        thread.join(10)


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
