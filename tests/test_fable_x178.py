import unittest

import direct_run

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import packet


def test_x178_name_before_namedfork_is_checked(tmp_path):
    """Real folders stand in for the macOS fork lookup: the guard sees the same path and is_file() is true.

    This proves what the guard decides, not that the macOS kernel resolves the path.
    """
    root = tmp_path.resolve()

    def put(rel):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("hunter2\n", encoding="utf-8")
        assert p.is_file()

    refused = (None, packet.SECRET_REASON)

    # The secret is the part before ..namedfork.
    for rel in (".env/..namedfork/data", "id_rsa/..namedfork/data", "conf/server.pem/..namedfork/rsrc"):
        put(rel)
        assert [m[1] for m in packet.mentions(f"see {rel}:1")] == [rel]
        assert packet.locate(root, rel) == refused, rel

    # The secret is under a real folder named ..namedfork: refused before the fix, and still refused.
    for rel in ("..namedfork/.env", "src/..namedfork/id_rsa", "x/..namedfork/.ssh/config",
                "x/..namedfork/server.pem", "..namedfork/tests/secrets_test.py"):
        put(rel)
        assert packet.locate(root, rel) == refused, rel

    # Ordinary names are still opened.
    for rel in ("main.py/..namedfork/data", "..namedfork/tests/test_main.py"):
        put(rel)
        assert packet.locate(root, rel) == (rel, None), rel


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
