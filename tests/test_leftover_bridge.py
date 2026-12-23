import unittest

import direct_run

import json
import socket
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import bridge


def ask_refresh(tmp_path, capsys, port=1):
    (tmp_path / "LIVE.json").write_text(json.dumps({"port": port, "token": "t"}), encoding="utf-8")
    with pytest.raises(SystemExit) as stop:
        bridge.main([str(tmp_path), "refresh"])
    assert stop.value.code == 3
    return json.loads(capsys.readouterr().out)


def test_connected_but_no_answer_in_time_is_busy(tmp_path, capsys, monkeypatch):
    real = socket.create_connection
    monkeypatch.setattr(bridge.socket, "create_connection", lambda address, timeout=None: real(address, timeout=0.5))
    server = socket.socket()
    try:
        server.bind(("127.0.0.1", 0))
        server.listen(5)        # the connection is made, and no answer ever comes
        out = ask_refresh(tmp_path, capsys, server.getsockname()[1])
    finally:
        server.close()
    assert out["live"] is True
    assert out["busy"] is True
    assert "still working" in out["note"]
    assert "ask again" in out["note"]


@pytest.mark.parametrize("error", [ConnectionRefusedError("refused"), socket.timeout("timed out")])
def test_no_connection_is_not_live(tmp_path, capsys, monkeypatch, error):
    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(bridge.socket, "create_connection", fail)
    out = ask_refresh(tmp_path, capsys)
    assert out["live"] is False
    assert "busy" not in out
    assert "the holder does not answer" in out["note"]


def test_reset_connection_is_not_live(tmp_path, capsys, monkeypatch):
    class Reset:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def sendall(self, data):
            raise ConnectionResetError("reset")

    monkeypatch.setattr(bridge.socket, "create_connection", lambda *args, **kwargs: Reset())
    out = ask_refresh(tmp_path, capsys)
    assert out["live"] is False
    assert "busy" not in out
    assert "the holder does not answer" in out["note"]


def test_docstring_tells_of_busy():
    assert '"busy": true' in bridge.__doc__


if __name__ == "__main__":        # it uses pytest's own marks or fixtures
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
