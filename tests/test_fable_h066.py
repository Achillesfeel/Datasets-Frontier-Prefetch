import unittest

import direct_run

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import bridge


def test_h066_flag_like_text_after_leading_flag_pairs(tmp_path, monkeypatch):
    sent = []

    def fake_call(index, path, payload):
        sent.append((path, payload))
        return {"packet": "held text\n", "bytes": 10}

    monkeypatch.setattr(bridge, "call", fake_call)
    monkeypatch.setattr(bridge, "utf8_out", lambda: None)
    monkeypatch.chdir(tmp_path)         # a stray output file would land here

    # arguments after `ask`, then the text, the size and the files they must give
    good = [
        # the text is last; a lone last argument is always the text
        (["--max-bytes", "9", "--out"], "--out", 9, []),
        (["--out", "f", "--max-bytes"], "--max-bytes", 24000, ["f"]),
        (["--out", "f", "--max-bytes", "9", "--out"], "--out", 9, ["f"]),
        # flags on both sides of the text
        (["--max-bytes", "9", "--out", "--out", "f"], "--out", 9, ["f"]),
        (["--out", "f", "--out", "--max-bytes", "9"], "--out", 9, ["f"]),
        (["--max-bytes", "9", "--max-bytes", "--out", "f"], "--max-bytes", 9, ["f"]),
        # plain texts and a text that comes first
        (["--max-bytes", "9", "--out", "f", "why"], "why", 9, ["f"]),
        (["--out", "f", "why", "--max-bytes", "9"], "why", 9, ["f"]),
        (["--out", "--max-bytes", "9"], "--out", 9, []),
    ]
    for args, text, size, files in good:
        sent.clear()
        assert bridge.main(["IDX", "ask"] + args) == 0, args
        assert sent == [("/ask", {"report": text, "max_bytes": size})], args
        assert [p.name for p in tmp_path.iterdir()] == files, args
        for p in tmp_path.iterdir():
            p.unlink()

    # still bad usage: nothing is asked and nothing is written
    sent.clear()
    for args in (["why", "--out"], ["--max-bytes", "9", "why", "--out"], ["--out", "f", "why", "more"]):
        assert bridge.main(["IDX", "ask"] + args) == 2, args
    assert sent == [] and list(tmp_path.iterdir()) == []


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
