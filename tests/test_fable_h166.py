import unittest

import direct_run

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import questions as q


def test_h166_php_hash_comment():
    lines = ["<?php", "#[Pure]", "function limit() {", "    // old limit was 5", "    # raise the limit to 10",
             "    return 10;", "}"]
    # A '//' comment in the same file is already non-code; a '#' comment must be too.
    assert q.comment("src/limit.php", lines[3], lines, 4)
    assert q.comment("src/limit.php", lines[4], lines, 5)
    # PHP 8 attributes and ordinary statements stay code.
    assert not q.comment("src/limit.php", lines[1], lines, 2)
    assert not q.comment("src/limit.php", lines[5], lines, 6)
    # A shebang on line 1 is still code, and '#' stays code in languages outside the table.
    assert not q.comment("bin/run.php", "#!/usr/bin/env php", ["#!/usr/bin/env php", "<?php"], 1)
    assert not q.comment("src/a.c", "#include <stdio.h>", ["#include <stdio.h>"], 1)


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
