"""Embedder.embed with a made-up tokenizer and session: each text gets its own vector back, whatever bucket and
call it went through. No model, card or onnxruntime is needed, so this runs where the real-model check is skipped."""
import importlib.util
from pathlib import Path
import sys
import unittest

scripts = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts"
sys.path.insert(0, str(scripts))
import meaning_packet as mp  # noqa: E402

PAD = 9


class Words:
    """A tokenizer: one token per word, the word's number as its id."""

    def encode_batch(self, texts):
        return [type("Encoding", (), {"ids": [int(w) for w in text.split()]})() for text in texts]


class Session:
    """A model. Every token's hidden state is (id, 1, 0), pads included, as a real model answers for pads too.
    With whole=True the first token holds the row instead, as [CLS] does: (sum of ids seen, tokens seen,
    hidden places that hold anything but the pad id)."""

    def __init__(self, np, whole):
        self.np, self.whole, self.shapes = np, whole, []

    def run(self, names, feed):
        np = self.np
        ids, mask = feed["input_ids"], feed["attention_mask"]
        self.shapes.append(ids.shape)
        hidden = np.stack([ids, np.ones_like(ids), np.zeros_like(ids)], axis=2).astype(np.float32)
        if self.whole:
            hidden[:, 0, :] = np.stack([(ids * mask).sum(1), mask.sum(1), ((1 - mask) * (ids != PAD)).sum(1)], axis=1)
        return [hidden]


def embedder(np, device, pool):
    e = mp.Embedder.__new__(mp.Embedder)                    # no model is loaded
    e.np, e.batch, e.pool, e.budget = np, 2, pool, 128      # 128 tokens a call: two rows of 64, one of anything longer
    e.tok, e.pad, e.sess, e.device = Words(), PAD, Session(np, pool == "cls"), device
    e.inputs = ["input_ids", "attention_mask"]
    return e


def unit(np, rows):
    rows = np.asarray(rows, dtype=np.float32)
    return rows / np.linalg.norm(rows, axis=1, keepdims=True)


@unittest.skipIf(importlib.util.find_spec("numpy") is None, "needs numpy")
class BucketedRowsOffline(unittest.TestCase):
    # Buckets 128, 64, 128, 64, 256, 64, visited shortest first, so the calls reorder the texts, and the
    # three short ones need two calls.
    lengths = [100, 2, 70, 3, 130, 1]

    def texts(self):
        return [" ".join(str(10 * (i + 1) + t % 7) for t in range(n)) for i, n in enumerate(self.lengths)]

    def sums(self):
        return [sum(10 * (i + 1) + t % 7 for t in range(n)) for i, n in enumerate(self.lengths)]

    def test_cls_vectors_come_back_in_input_order_with_pads_masked(self):
        import numpy as np
        want = unit(np, [(s, n, 0) for s, n in zip(self.sums(), self.lengths)])
        shapes = {}
        for device in ("cpu", "dml:0"):
            e = embedder(np, device, "cls")
            got = e.embed(self.texts())
            self.assertEqual(got.shape, (6, 3), device)
            np.testing.assert_allclose(got, want, rtol=1e-5, atol=1e-6, err_msg=device)
            shapes[device] = e.sess.shapes
        # On a card every call of a length is full; the processor gets only the rows there are.
        self.assertEqual(shapes["cpu"], [(2, 64), (1, 64), (1, 128), (1, 128), (1, 256)])
        self.assertEqual(shapes["dml:0"], [(2, 64), (2, 64), (1, 128), (1, 128), (1, 256)])

    def test_mean_vectors_count_only_real_tokens(self):
        import numpy as np
        want = unit(np, [(s / n, 1, 0) for s, n in zip(self.sums(), self.lengths)])   # a counted pad would pull towards 9
        for device in ("cpu", "dml:0"):
            got = embedder(np, device, "mean").embed(self.texts())
            np.testing.assert_allclose(got, want, rtol=1e-5, atol=1e-6, err_msg=device)

    def test_long_texts_either_side_of_a_short_one_keep_their_places(self):
        import numpy as np
        got = embedder(np, "cpu", "cls").embed(["1 " * 300, "5", "2 " * 300])
        np.testing.assert_allclose(got, unit(np, [(300, 300, 0), (5, 1, 0), (600, 300, 0)]), rtol=1e-5, atol=1e-6)


if __name__ == "__main__":
    unittest.main()
