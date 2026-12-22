"""X170: the device choice must survive a model folder that the running user cannot write."""

try:
    import numpy  # noqa: F401  loaded before any patch of sys.modules: dropped from there, it cannot load twice in one process
except ImportError:
    numpy = None
import unittest

import direct_run

from pathlib import Path
import sys
import types

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import meaning_packet as mp


def test_x170_choice_kept_when_model_folder_is_read_only(tmp_path, monkeypatch):
    model = tmp_path / "opt" / "models" / "bge"
    model.mkdir(parents=True)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    fake = types.SimpleNamespace(__version__="1.0.0", get_available_providers=lambda: ["CPUExecutionProvider"])
    monkeypatch.setitem(sys.modules, "onnxruntime", fake)

    # What a root-owned or read-only mounted model folder does on Linux and macOS: every write in it is refused.
    real_write = Path.write_text

    def write_text(self, *args, **kwargs):
        if self.parent == model:
            raise PermissionError(13, "Permission denied", str(self))
        return real_write(self, *args, **kwargs)
    monkeypatch.setattr(Path, "write_text", write_text)

    timed = []

    def time_device(given, device, pool):
        timed.append(device)
        return 5.0
    monkeypatch.setattr(mp, "time_device", time_device)

    first = mp.fastest(str(model), "cls")
    second = mp.fastest(str(model), "cls")

    assert first == ("cpu", {"cpu": 5.0})
    assert second == first
    assert not (model / mp.CHOICE_FILE).exists()
    assert timed == ["cpu"], f"the second run timed the devices again: {timed}"


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
