import unittest

import direct_run

from datetime import datetime, timezone
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))

import packet


def clock():
    return datetime(2026, 1, 1, tzinfo=timezone.utc)


def places(text):
    return [(path, line) for _, path, line in packet.mentions(text)]


def test_bare_deploy_key_is_prose():
    assert places("rotate the deploy_key setting in app.py") == [("app.py", None)]


def test_deploy_key_with_a_folder_or_line_still_counts():
    assert places("see config/deploy_key and deploy_key:3") == [("config/deploy_key", None), ("deploy_key", 3)]


@pytest.mark.parametrize("text, expected", [
    ("Fix the bug in [packet.py]", [("packet.py", None)]),
    ("Fix [src/app.py].", [("src/app.py", None)]),
    ("Fix [app.py:10]", [("app.py", 10)]),
    ("Fix [app.py]:10", [("app.py", 10)]),
    ("Fix [[app.py]]", [("app.py", None)]),
    ("Fix [app.py, src/b.py]", [("app.py", None), ("src/b.py", None)]),
    ("Fix [[id].tsx] and [pages/[id].tsx:4]", [("[id].tsx", None), ("pages/[id].tsx", 4)]),
])
def test_brackets_around_a_name_are_removed(text, expected):
    assert places(text) == expected


@pytest.mark.parametrize("path", ["[id].tsx", "pages/[id].tsx", "[lang]/page.tsx", "app/[[...slug]]/page.tsx"])
def test_brackets_inside_a_name_stay(path):
    assert places(f"Fix {path} now") == [(path, None)]


@pytest.mark.parametrize("text, expected", [
    ("[app.py](src/app.py)", [("src/app.py", None)]),
    ("[app.py:10](src/app.py)", [("src/app.py", 10)]),
    ("[app.py:10](src/app.py:12)", [("app.py", 10), ("src/app.py", 12)]),        # two different lines: both are kept
    ("[app.py]: src/app.py", [("src/app.py", None)]),
    ("[app.py](https://example.com/app.py)", [("app.py", None)]),
    ("[app.py:10](#usage)", [("app.py", 10)]),
])
def test_link_labels(text, expected):
    assert places(text) == expected


def test_a_brief_with_only_a_bracketed_name_builds(tmp_path, capsys):
    root = tmp_path / "root"
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    brief = tmp_path / "brief.md"
    brief.write_text("Fix the bug in [app.py]\n", encoding="utf-8")
    code = packet.main(["--root", str(root), "--brief", str(brief)], clock=clock)
    row = json.loads(capsys.readouterr().out)[0]
    assert code == 0, row
    assert row["files"] == ["src/app.py"]


def test_a_refreshed_listing_is_used_for_test_mentions(tmp_path):
    root = tmp_path / "root"
    (root / "src").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    brief = tmp_path / "brief.md"
    batch = packet.Batch()

    def build(text):
        brief.write_text(text, encoding="utf-8")
        return packet.build(root, brief, [], 30, list(packet.DEFAULT_TESTS), 24000, clock, batch)

    assert build("Fix src/app.py\n")[2] == []
    (root / "tests" / "test_app.py").write_text("import app\n", encoding="utf-8")
    # The bare name is found by name, which lists the root again.
    result = build("Fix app.py\n")
    assert result[1] == ["src/app.py"]
    assert result[2] == ["tests/test_app.py"]
    # A later brief that needs no fresh listing sees the stored one.
    assert build("Fix src/app.py\n")[2] == ["tests/test_app.py"]


if __name__ == "__main__":        # it uses pytest's own marks or fixtures
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
