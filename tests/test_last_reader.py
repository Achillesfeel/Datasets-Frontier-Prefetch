"""Faults the last reader found in the fixes themselves."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import packet  # noqa: E402


class Links(unittest.TestCase):
    def paths(self, text):
        return [(path, line) for _, path, line in packet.mentions(text)]

    def test_a_label_the_root_can_read_is_never_lost_to_its_target(self):
        for target in ("C:/repo/src/app.py", "../src/app.py", "docs/app.py"):
            with self.subTest(target=target):
                self.assertIn(("src/app.py", 7), self.paths(f"See [src/app.py:7]({target})."))

    def test_the_target_always_gets_the_labels_line(self):
        self.assertEqual(self.paths("[pkg/app.py:200](src/pkg/app.py)"), [("pkg/app.py", 200), ("src/pkg/app.py", 200)])
        self.assertEqual(self.paths("[src/app.py:200](./src/app.py)"), [("./src/app.py", 200)])

    def test_two_different_lines_are_both_kept(self):
        self.assertEqual(self.paths("[src/app.py:7](src/app.py:200)"), [("src/app.py", 7), ("src/app.py", 200)])

    def test_a_bare_label_still_gives_way_to_the_fuller_target(self):
        self.assertEqual(self.paths("[app.py](src/app.py)"), [("src/app.py", None)])
        self.assertEqual(self.paths("[app.py:7](src/app.py)"), [("src/app.py", 7)])


if __name__ == "__main__":
    unittest.main()
