import unittest

import direct_run

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import bridge


def status_note(index, capsys):
    with pytest.raises(SystemExit) as stop:
        bridge.main([str(index), "status"])
    assert stop.value.code == 3
    out = json.loads(capsys.readouterr().out)
    assert out["live"] is False
    return out["note"]


@pytest.mark.parametrize("port", ["Infinity", "1e999"])
def test_infinite_port_is_not_usable(tmp_path, capsys, port):
    (tmp_path / "LIVE.json").write_text('{"port": ' + port + ', "token": "t"}', encoding="utf-8")
    assert "LIVE.json is there but not usable: OverflowError" in status_note(tmp_path, capsys)


@pytest.mark.parametrize("body, missing", [(b"not json", 0), (b'{"a": 1', 5)])
def test_unreadable_answer_is_not_called_silence(tmp_path, capsys, body, missing):
    class Holder(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Length", str(len(body) + missing))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Holder)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        live = {"port": server.server_address[1], "token": "t"}
        (tmp_path / "LIVE.json").write_text(json.dumps(live), encoding="utf-8")
        note = status_note(tmp_path, capsys)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    assert "no usable answer came from the holder" in note
    assert "does not answer" not in note


def test_failed_connection_keeps_its_message(tmp_path, capsys, monkeypatch):
    def refuse(*args):
        raise ConnectionRefusedError("refused")

    monkeypatch.setattr(bridge, "post", refuse)
    (tmp_path / "LIVE.json").write_text('{"port": 1, "token": "t"}', encoding="utf-8")
    assert "the holder does not answer: refused" in status_note(tmp_path, capsys)


if __name__ == "__main__":        # it uses pytest's own marks or fixtures
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
