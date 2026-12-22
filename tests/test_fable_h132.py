import unittest

import direct_run

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import meaning_packet as mp


class Row(list):
    def __matmul__(self, q):
        return sum(a * b for a, b in zip(self, q))


class Scores(list):
    def tolist(self):
        return list(self)


class Matrix:
    """Stands in for a model's chunk vectors and counts the work rank asks of it."""

    def __init__(self, rows):
        self.rows, self.row_reads, self.products = rows, 0, 0

    def __getitem__(self, i):
        self.row_reads += 1
        return Row(self.rows[i])

    def __matmul__(self, q):
        self.products += 1
        return Scores(sum(a * b for a, b in zip(r, q)) for r in self.rows)


def test_h132_one_product_per_model():
    docs = ["a.py\nalpha", "b.py\nbravo", "c.py\ncharlie"]
    kw = mp.Keywords(docs)
    first = Matrix([[1.0, 0.0], [0.0, 1.0], [0.5, 0.5]])
    second = Matrix([[1.0, 0.0], [0.0, 1.0], [0.5, 0.5]])
    order = mp.rank(kw, "zebra", [first, second], [[0.0, 1.0], [0.0, 1.0]], len(docs))
    assert order == [1, 2, 0]
    # one vectorised product per model, and no per-chunk row read or dot product
    assert (first.products, second.products) == (1, 1)
    assert (first.row_reads, second.row_reads) == (0, 0)


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
