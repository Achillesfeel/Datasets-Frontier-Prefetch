import unittest

import direct_run

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import embed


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


def test_h077_empty_real_row_attends():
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


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
