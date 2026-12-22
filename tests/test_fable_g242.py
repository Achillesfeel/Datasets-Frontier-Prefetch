import unittest

import direct_run

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import questions as q


def test_g242_php_hash_and_html_comments():
    php = ["<?php", "# limit is 300", "#[Attribute]", "$limit = 300;"]
    assert q.comment("a.php", "# limit is 300", php, 2) is True
    assert q.comment("a.php", "  # limit is 300") is True
    # PHP 8 attributes and ordinary statements stay code
    assert q.comment("a.php", "#[Attribute]", php, 3) is False
    assert q.comment("a.php", "$limit = 300;", php, 4) is False
    # a shebang on line 1 is code, as for the other hash-comment languages
    assert q.comment("a.php", "#!/usr/bin/env php", ["#!/usr/bin/env php"], 1) is False
    for name in ("a.vue", "a.svelte", "a.html"):
        assert q.comment(name, "<!-- limit is 300 -->", ["<!-- limit is 300 -->"], 1) is True
        assert q.comment(name, "<div>300</div>", ["<div>300</div>"], 1) is False
    # languages where a leading # is code are unchanged
    assert q.comment("a.c", "#include <x.h>") is False
    assert q.comment("a.rs", "#[derive(Debug)]") is False


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
