"""Tests for embed.py. Offline."""
import sys
import types

import numpy as np
import pytest

import embed


def test_device_names_pick_the_right_provider(monkeypatch, tmp_path):
    seen = []
    picked = ["cpu"]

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

    class Session:
        def __init__(self, path, so, providers=None):
            seen.append(providers)

        def get_providers(self):
            return ["CPUExecutionProvider"]

        def get_inputs(self):
            return []

    monkeypatch.setitem(sys.modules, "onnxruntime", types.SimpleNamespace(
        SessionOptions=types.SimpleNamespace, InferenceSession=Session))
    monkeypatch.setitem(sys.modules, "tokenizers", types.SimpleNamespace(Tokenizer=Tok))
    monkeypatch.setattr(embed, "mp", types.SimpleNamespace(
        model_dir=lambda m: (tmp_path, tmp_path / "model.onnx"), fastest=lambda m, p: (picked[0],)))

    cpu, cuda, dml = "CPUExecutionProvider", "CUDAExecutionProvider", "DmlExecutionProvider"
    good = {"cpu": [cpu], "cuda": [cuda, cpu], "cuda:1": [(cuda, {"device_id": 1}), cpu]}
    for name in ("dml:1", "dml: 1", "dml:+1", "dml:1:label"):
        good[name] = [(dml, {"device_id": 1}), cpu]
    for name, providers in good.items():
        embed.Gpu("m", device=name)
        assert seen[-1] == providers, name
        picked[0] = name
        embed.Gpu("m")
        assert seen[-1] == providers, "auto " + name

    count = len(seen)
    for bad in ("dml", "dml:", "gpu", "gpu:0", "CUDA:1", "xyz:3", "cpu:0"):
        with pytest.raises(ValueError, match="unknown device"):
            embed.Gpu("m", device=bad)
    assert len(seen) == count


class FakeSession:
    def __init__(self):
        self.masks = []

    def run(self, _, feed):
        mask = feed["attention_mask"]
        self.masks.append(mask.copy())
        rows, length = mask.shape
        return [np.ones((rows, length, 4), dtype=np.float32)]


def make(fixed):
    g = embed.Gpu.__new__(embed.Gpu)
    g.budget, g.pad, g.pool, g.fixed = 256, 0, "mean", fixed
    g.inputs = ["input_ids", "attention_mask"]
    g.sess = FakeSession()
    return g


def test_empty_real_row_attends():
    for fixed in (False, True):
        g = make(fixed)
        vec = g._run([[], [5, 6, 7]], 64)
        mask = g.sess.masks[0]
        assert mask.shape[0] == (4 if fixed else 2)
        # every row, real or padding, attends to at least one token
        assert (mask.sum(1) >= 1).all(), mask.sum(1)
        # the non-empty row's mask is untouched
        assert mask[1].sum() == 3
        assert vec.shape == (2, 4)
        assert np.isfinite(vec).all()
        # the real empty row must not come back as a zero vector
        assert np.linalg.norm(vec[0].astype(np.float32)) > 0.5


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


def test_card_number_that_is_no_number_gets_the_device_message(monkeypatch, tmp_path):
    seen = stand_in(monkeypatch, tmp_path)
    for bad in ("cuda:x", "dml:first", "cuda:-1", "dml:-2", "dml::1"):
        with pytest.raises(ValueError, match="unknown device .*use auto, cpu, cuda, cuda:N or dml:N"):
            embed.Gpu("m", device=bad)
    assert seen == []                                        # refused before any session is made
    embed.Gpu("m", device="cuda:0")                          # card 0 is still a card
    assert seen == [[(CUDA, {"device_id": 0}), CPU]]


def test_auto_choice_without_a_card_number_gets_the_device_message(monkeypatch, tmp_path):
    seen = stand_in(monkeypatch, tmp_path, picked="dml")
    with pytest.raises(ValueError, match="unknown device 'dml'"):
        embed.Gpu("m")
    assert seen == []


def test_card_that_did_not_load_is_reported_as_cpu(monkeypatch, tmp_path):
    stand_in(monkeypatch, tmp_path, loads=(CPU,), picked="cuda:1")
    got = {name: embed.Gpu("m", device=name) for name in ("cuda", "cuda:0", "dml:1", "auto")}
    assert {name: (g.device, g.fixed) for name, g in got.items()} == {name: ("cpu", False) for name in got}


def test_card_that_loaded_keeps_its_name(monkeypatch, tmp_path):
    stand_in(monkeypatch, tmp_path)
    for name in ("cpu", "cuda", "cuda:1", "dml:0"):
        g = embed.Gpu("m", device=name)
        assert (g.device, g.fixed) == (name, name != "cpu")


def test_empty_batch_stacks_with_a_real_one(monkeypatch, tmp_path):
    stand_in(monkeypatch, tmp_path)
    g = embed.Gpu("m", device="cpu")
    empty = g.embed([])
    assert (empty.shape, empty.dtype) == ((0, 6), np.float16)
    assert np.vstack([empty, g.embed(["one two", "three"])]).shape == (2, 6)
    assert g.embed([]).shape == (0, 6)
    assert g.chunks == 2                                     # an empty batch counts nothing


def test_empty_batch_when_the_model_names_no_width(monkeypatch, tmp_path):
    stand_in(monkeypatch, tmp_path, shape=("batch", "tokens", "width"), width=4)
    g = embed.Gpu("m", device="cuda")
    empty = g.embed([])
    assert empty.shape == (0, 4)
    assert (g.chunks, g.tokens) == (0, 0)                    # finding the width is not counted as work
