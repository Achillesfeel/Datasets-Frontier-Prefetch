"""Puts the skill's scripts where the tests can import them."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts"))
