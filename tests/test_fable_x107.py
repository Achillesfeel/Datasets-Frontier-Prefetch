"""replace_file must not retry a PermissionError off Windows: there the refusal is permanent.

The POSIX condition is simulated by giving holder a stand-in `os` whose name is "posix" and whose replace
always refuses, and a stand-in `time` that records sleeps instead of sleeping.
"""

import unittest

import direct_run

import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import holder  # noqa: E402


def test_x107_no_retry_off_windows(tmp_path, monkeypatch):
    tmp, dest = str(tmp_path / "LIVE.json.tmp"), str(tmp_path / "LIVE.json")
    calls, sleeps = [], []

    def refuse(a, b):
        calls.append((a, b))
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(holder, "time", types.SimpleNamespace(sleep=sleeps.append))

    monkeypatch.setattr(holder, "os", types.SimpleNamespace(name="posix", replace=refuse))
    with pytest.raises(PermissionError):
        holder.replace_file(tmp, dest)
    assert len(calls) == 1, f"os.replace was tried {len(calls)} times on POSIX"
    assert sleeps == [], f"slept {len(sleeps)} times on POSIX before the error was raised"

    del calls[:], sleeps[:]
    monkeypatch.setattr(holder, "os", types.SimpleNamespace(name="nt", replace=refuse))
    with pytest.raises(PermissionError):
        holder.replace_file(tmp, dest)
    assert len(calls) == 20                                # Windows keeps its retries
    assert len(sleeps) == 19


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
