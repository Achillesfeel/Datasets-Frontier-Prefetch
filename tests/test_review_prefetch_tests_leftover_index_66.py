"""Review slice prefetch-tests-leftover_index-66: refusals that the line-number fixtures leave out on purpose."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import job_packet  # noqa: E402


class JobPacketControlCharacters(unittest.TestCase):
    def test_c678_job_packet_refuses_a_form_feed_and_the_separator_characters(self):
        """test_line_numbers.py keeps these out of its JOB fixture because job_packet refuses them; this is that refusal."""
        for char in ("\x0c", "\x1c", "\x1d", "\x1e"):
            with self.subTest(char=repr(char)), tempfile.TemporaryDirectory() as folder:
                base = Path(folder)
                root = base / "proj"
                root.mkdir()
                (root / "job.py").write_bytes(f"a = 1\nb = 2{char}c\n".encode("utf-8"))
                files = base / "files.json"
                files.write_text(json.dumps(["job.py"]), encoding="utf-8")
                with self.assertRaises(ValueError) as caught:
                    job_packet.build(root, files, base / "job", 300_000)
                self.assertEqual(str(caught.exception), f"binary or control characters in job.py: U+{ord(char):04X}")
                self.assertFalse((base / "job").exists())       # a refused job leaves no packet with drifted numbers


if __name__ == "__main__":
    unittest.main()
