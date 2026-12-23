"""Review slice prefetch-code-embed-38: device names, a card that did not load, and the width of an empty batch.

Behavioural tests of embed.Gpu with a stand-in runtime and tokenizer: no model, no card, nothing downloaded.
"""

import unittest

import direct_run

import sys
import types
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import embed  # noqa: E402

CPU, CUDA = "CPUExecutionProvider", "CUDAExecutionProvider"


def stand_in(monkeypatch, tmp_path, loads=(CUDA, "DmlExecutionProvider", CPU), shape=(None, None, 6), width=6, picked="cpu"):
    """Put a fake runtime under embed.Gpu. Returns the list of provider lists each session was asked for."""
    seen = []

    class Tok:
        @classmethod
        def from_file(cls, path):
            return cls()

        def no_padding(self):
            pass

        def enable_truncation(self, n):
            pass

        def token_to_id(self, t):
            return 0

        def encode_batch(self, texts):
            return [types.SimpleNamespace(ids=[1] * len(t.split())) for t in texts]

    class Session:
        def __init__(self, path, so, providers=None):
            seen.append(providers)
            names = [p if isinstance(p, str) else p[0] for p in providers]
            self.got = [n for n in names if n in loads]      # as the runtime: a provider that cannot load is dropped

        def get_providers(self):
            return self.got

        def get_inputs(self):
            return [types.SimpleNamespace(name="input_ids"), types.SimpleNamespace(name="attention_mask")]

        def get_outputs(self):
            return [types.SimpleNamespace(shape=list(shape))]

        def run(self, _, feed):
            rows, length = feed["input_ids"].shape
            return [np.ones((rows, length, width), dtype=np.float32)]

    monkeypatch.setitem(sys.modules, "onnxruntime", types.SimpleNamespace(
        SessionOptions=types.SimpleNamespace, InferenceSession=Session))
    monkeypatch.setitem(sys.modules, "tokenizers", types.SimpleNamespace(Tokenizer=Tok))
    monkeypatch.setattr(embed, "mp", types.SimpleNamespace(
        model_dir=lambda m: (tmp_path, tmp_path / "model.onnx"), fastest=lambda m, p: (picked,)))
    return seen


def test_c463_reveals_bug_card_number_that_is_no_number_gets_the_device_message(monkeypatch, tmp_path):
    seen = stand_in(monkeypatch, tmp_path)
    for bad in ("cuda:x", "dml:first", "cuda:-1", "dml:-2", "dml::1"):
        print("PROOF_REACHED", bad, flush=True)
        with pytest.raises(ValueError, match="unknown device .*use auto, cpu, cuda, cuda:N or dml:N"):
            embed.Gpu("m", device=bad)
    assert seen == []                                        # refused before any session is made
    embed.Gpu("m", device="cuda:0")                          # card 0 is still a card
    assert seen == [[(CUDA, {"device_id": 0}), CPU]]


def test_c463_reveals_bug_auto_choice_without_a_card_number_gets_the_device_message(monkeypatch, tmp_path):
    seen = stand_in(monkeypatch, tmp_path, picked="dml")
    print("PROOF_REACHED", flush=True)
    with pytest.raises(ValueError, match="unknown device 'dml'"):
        embed.Gpu("m")
    assert seen == []


def test_c464_reveals_bug_card_that_did_not_load_is_reported_as_cpu(monkeypatch, tmp_path):
    stand_in(monkeypatch, tmp_path, loads=(CPU,), picked="cuda:1")
    got = {name: embed.Gpu("m", device=name) for name in ("cuda", "cuda:0", "dml:1", "auto")}
    print("PROOF_REACHED", flush=True)
    assert {name: (g.device, g.fixed) for name, g in got.items()} == {name: ("cpu", False) for name in got}


def test_c464_card_that_loaded_keeps_its_name(monkeypatch, tmp_path):
    stand_in(monkeypatch, tmp_path)
    for name in ("cpu", "cuda", "cuda:1", "dml:0"):
        g = embed.Gpu("m", device=name)
        assert (g.device, g.fixed) == (name, name != "cpu")


def test_c465_reveals_bug_empty_batch_stacks_with_a_real_one(monkeypatch, tmp_path):
    stand_in(monkeypatch, tmp_path)
    g = embed.Gpu("m", device="cpu")
    empty = g.embed([])
    print("PROOF_REACHED", flush=True)
    assert (empty.shape, empty.dtype) == ((0, 6), np.float16)
    assert np.vstack([empty, g.embed(["one two", "three"])]).shape == (2, 6)
    assert g.embed([]).shape == (0, 6)
    assert g.chunks == 2                                     # an empty batch counts nothing


def test_c465_reveals_bug_empty_batch_when_the_model_names_no_width(monkeypatch, tmp_path):
    stand_in(monkeypatch, tmp_path, shape=("batch", "tokens", "width"), width=4)
    g = embed.Gpu("m", device="cuda")
    empty = g.embed([])
    print("PROOF_REACHED", flush=True)
    assert empty.shape == (0, 4)
    assert (g.chunks, g.tokens) == (0, 0)                    # finding the width is not counted as work


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
