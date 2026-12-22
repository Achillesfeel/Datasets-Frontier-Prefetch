import unittest

import direct_run

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import save


def test_h177_retry_after_failed_append_starts_on_fresh_line(tmp_path, monkeypatch):
    s = save.Saver(tmp_path, "m", 8)
    s.add_file({"p": "a.py", "s": 1, "m": 1, "c": []})
    s._files()
    assert "a.py" in s.done

    real = open
    state = {"fail": True}

    def flaky(file, mode="r", *args, **kwargs):
        if state["fail"] and mode == "a" and str(file).endswith("files.jsonl"):
            state["fail"] = False
            with real(file, "a", encoding="utf-8") as fh:
                fh.write('{"p":"a.py","del')            # the part that reached the disk before it filled
            raise OSError(28, "No space left on device")
        return real(file, mode, *args, **kwargs)

    monkeypatch.setattr(save, "open", flaky, raising=False)
    with pytest.raises(OSError):
        s.remove_files(["a.py"])
    s.remove_files(["a.py"])                             # space was freed: the same process tries again
    s.closed = True                                      # no dump at process end

    again = save.Saver(tmp_path, "m", 8)
    again.closed = True
    assert "a.py" not in again.done                      # the removal must survive the failed first append


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
