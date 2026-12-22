"""H082: a failed packet write must not destroy the packet from an earlier run."""

import unittest

import direct_run

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import folder_packet as fp


def test_h082_failed_write_keeps_old_packet(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "notes.md").write_text("first finding\n", encoding="utf-8", newline="\n")
    out = tmp_path / "packets" / "proj.md"

    row = fp.make(0, root, out, 300_000, 2_500)
    assert row["ok"] is True
    good = out.read_text(encoding="utf-8")
    assert good.startswith(fp.MARKER) and "(Shown:" in good

    def disk_full(path, mode="r", *args, **kwargs):
        # What a full disk does: the file is opened and truncated, part is written, then the write fails.
        f = open(path, mode, *args, **kwargs)
        if "w" in mode:
            real = f.write

            def write(data):
                real(data[:20])
                raise OSError(28, "No space left on device")
            f.write = write
        return f

    with monkeypatch.context() as m:
        m.setattr(fp, "open", disk_full, raising=False)
        row = fp.make(0, root, out, 300_000, 2_500)

    assert row["ok"] is False
    assert "No space left" in row["error"]
    # The earlier good packet is intact, not empty or cut off.
    assert out.read_text(encoding="utf-8") == good
    # No temporary file is left beside it.
    assert [p.name for p in out.parent.iterdir()] == ["proj.md"]
    # A rerun succeeds without anyone deleting anything by hand.
    row = fp.make(0, root, out, 300_000, 2_500)
    assert row["ok"] is True
    assert out.read_text(encoding="utf-8") == good


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
