"""H100: the holder must send a reply's headers and body in one socket send, so Nagle cannot hold the body back."""

import unittest

import direct_run

import argparse
import io
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import holder  # noqa: E402


class Sock:
    """A stand-in for the accepted socket: it hands over one request and records every send."""

    def __init__(self, request):
        self.request, self.sends = request, []

    def makefile(self, *args, **kwargs):
        return io.BytesIO(self.request)

    def sendall(self, data):
        self.sends.append(bytes(data))

    def send(self, data):
        self.sendall(data)
        return len(data)

    def setsockopt(self, *args):
        pass


def test_h100_reply_leaves_in_one_send(tmp_path, monkeypatch):
    server = SimpleNamespace(RequestHandlerClass=None, server_address=("127.0.0.1", 1),
                             serve_forever=lambda: None, server_close=lambda: None, shutdown=lambda: None)
    held = SimpleNamespace(load_seconds=0.0, files={}, hashes=[], device="cpu", asked=0, lock=threading.RLock(),
                           saver=SimpleNamespace(close=lambda: None), status=lambda: {"live": True},
                           ram_mb=lambda: 0.0, stalled=lambda base, per_text: (0, 0),
                           release_gpu=lambda idle: False)
    monkeypatch.setattr(holder, "listen", lambda port: server)
    monkeypatch.setattr(holder, "Held", lambda *args: held)
    monkeypatch.setattr(holder.reservation, "Reservation",
                        lambda index: SimpleNamespace(notes=[], release=lambda: None))
    holder.start(argparse.Namespace(root=str(tmp_path), index=str(tmp_path), model="m", count=None, port=0,
                                    reserve=False, every=0, ram_mb=3000, gpu_idle=0, card_timeout=60))
    sock = Sock(b"POST /status HTTP/1.0\r\nContent-Length: 0\r\n\r\n")
    server.RequestHandlerClass(sock, ("127.0.0.1", 2), server)   # no token: answered 403 through _send
    reply = b"".join(sock.sends)
    assert reply.startswith(b"HTTP/1.0 403")
    assert reply.endswith(b'{"error": "wrong or missing token"}')
    assert len(sock.sends) == 1, f"headers and body left in {len(sock.sends)} sends"


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
