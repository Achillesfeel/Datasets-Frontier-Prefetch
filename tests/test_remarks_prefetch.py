import unittest

import direct_run

import json
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import prefetch  # noqa: E402

DEPTH = 100000
DEEP = b"[" * DEPTH + b"]" * DEPTH
HEADERS = b"HTTP/2.0 200 OK\r\nDate: Wed, 01 Jan 2025 00:00:00 GMT\r\n\r\n"
SERVER_NOW = 1735689600


def test_percent_encoded_braces_are_accepted():
    path = "repos/o/r/contents/%7B%7Bcookiecutter.project_slug%7D%7D/setup.py"
    assert prefetch.endpoint(path) == path


@pytest.mark.parametrize("path", ["repos/{owner}/{repo}/pulls", "repos/:owner/:repo/pulls"])
def test_raw_placeholders_are_refused_and_the_message_names_encoded_braces(path):
    with pytest.raises(ValueError) as caught:
        prefetch.endpoint(path)
    assert "%3A" in str(caught.value)
    assert "%7B" in str(caught.value) and "%7D" in str(caught.value)


@pytest.mark.parametrize("seconds, waits", [(109, False), (200, True)])
def test_reset_wait_must_leave_room_for_the_retry(monkeypatch, seconds, waits):
    clock = [1000.0]
    sleeps = []
    calls = []

    def sleep(delay):
        sleeps.append(delay)
        clock[0] += delay

    def run(command, **kwargs):
        if command[-1] == "rate_limit":
            limits = {"resources": {"core": {"remaining": 0, "reset": SERVER_NOW + 107}}}
            return subprocess.CompletedProcess(command, 0, HEADERS + json.dumps(limits).encode(), b"")
        calls.append(command)
        if len(calls) == 1:
            return subprocess.CompletedProcess(command, 1, b"", b"gh: API rate limit exceeded (HTTP 403)")
        return subprocess.CompletedProcess(command, 0, b"{}", b"")

    monkeypatch.setattr(prefetch, "time", SimpleNamespace(
        monotonic=lambda: clock[0], sleep=sleep, time=lambda: SERVER_NOW,
        strftime=time.strftime, gmtime=time.gmtime))
    monkeypatch.setattr(prefetch.subprocess, "run", run)
    row = prefetch.read_one("gh", "repos/o/r", None, deadline_at=clock[0] + seconds)
    if waits:
        assert row["ok"] is True
        assert sleeps == [108]
    else:
        assert sleeps == []
        assert row["exit"] == 1
        assert "HTTP 403" in row["error"] and "resets at 2025-01-01T00:01:47Z" in row["error"]


@pytest.mark.parametrize("paginate", [False, True])
def test_deeply_nested_reply_is_an_error_row(monkeypatch, paginate):
    monkeypatch.setattr(prefetch.subprocess, "run",
                        lambda command, **kwargs: subprocess.CompletedProcess(command, 0, DEEP, b""))
    row = prefetch.read_one("gh", "repos/o/r", None, paginate=paginate)
    assert row["ok"] is False and row["exit"] == 1 and row["data"] is None
    assert "nested too deeply" in row["error"]


def test_deeply_nested_rate_limit_reply_is_a_failed_lookup(monkeypatch):
    monkeypatch.setattr(prefetch.subprocess, "run",
                        lambda command, **kwargs: subprocess.CompletedProcess(command, 0, HEADERS + DEEP, b""))
    limits = prefetch.Limits()
    limits.learn("gh", "core", "API rate limit exceeded (HTTP 403)", None)
    assert limits.failed_lookups == 1
    assert limits.hold("core") is None


def run_batch(monkeypatch, capsys, bad, jsonl):
    def read_one(gh, path, *rest):
        if path == "repos/o/bad":
            return bad(path)
        return {"path": path, "ok": True, "exit": 0, "data": {"n": 1}}

    monkeypatch.setattr(prefetch, "find_gh", lambda: "gh")
    monkeypatch.setattr(prefetch, "read_one", read_one)
    code = prefetch.main(["repos/o/bad", "repos/o/good"] + (["--jsonl"] if jsonl else []))
    out = capsys.readouterr().out
    if jsonl:
        rows = sorted((json.loads(line) for line in out.splitlines()), key=lambda row: row["index"])
        assert [row["index"] for row in rows] == [0, 1]
    else:
        rows = json.loads(out)
    assert code == 1
    assert [row["path"] for row in rows] == ["repos/o/bad", "repos/o/good"]
    assert rows[1]["ok"] is True and rows[1]["data"] == {"n": 1}
    assert rows[0]["ok"] is False and rows[0]["exit"] == 1 and rows[0]["data"] is None
    return rows[0]


@pytest.mark.parametrize("jsonl", [False, True])
def test_worker_exception_keeps_the_other_rows(monkeypatch, capsys, jsonl):
    def bad(path):
        raise RuntimeError("worker broke")

    row = run_batch(monkeypatch, capsys, bad, jsonl)
    assert row["error"] == "RuntimeError: worker broke"


@pytest.mark.parametrize("jsonl", [False, True])
def test_row_too_deep_to_print_keeps_the_other_rows(monkeypatch, capsys, jsonl):
    def bad(path):
        data = []
        for _ in range(DEPTH):
            data = [data]
        return {"path": path, "ok": True, "exit": 0, "data": data}

    row = run_batch(monkeypatch, capsys, bad, jsonl)
    assert "nested too deeply" in row["error"]


if __name__ == "__main__":        # it uses pytest's own marks or fixtures
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
