"""Faults the last reader found in the changes made for 1.11.3. Behavioural and offline."""
import json
import os
from pathlib import Path
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts"
sys.path.insert(0, str(SCRIPTS))
import bridge  # noqa: E402
import count  # noqa: E402
import lane  # noqa: E402
import meaning_packet  # noqa: E402
import packet  # noqa: E402
import prefetch  # noqa: E402
import questions  # noqa: E402


@pytest.mark.skipif(os.name != "nt", reason="online-only marks are read on Windows")
def test_a_file_marked_online_only_in_the_listing_alone_is_not_asked(tmp_path, monkeypatch):
    (tmp_path / "a.txt").write_text("one", encoding="utf-8")
    asked = []
    monkeypatch.setattr(count, "online_only", lambda st, path="": True)      # what the listing says of it
    real = os.stat
    monkeypatch.setattr(count.os, "stat", lambda p, *a, **k: asked.append(str(p)) or real(p, *a, **k))
    away = set()
    count.walk(str(tmp_path), away=away)
    assert away == {"a.txt"} and not [p for p in asked if p.endswith("a.txt")]


def test_a_report_that_cannot_be_looked_at_does_not_end_the_run(tmp_path, monkeypatch):
    (tmp_path / "one.md").write_text("q", encoding="utf-8")
    (tmp_path / "folder.md").mkdir()

    def is_file(self):
        raise PermissionError(13, "Permission denied")
    monkeypatch.setattr(Path, "is_file", is_file)
    reports = []
    assert meaning_packet.add_reports(reports, tmp_path) == "" and [p.name for p in reports] == ["one.md"]


@pytest.mark.parametrize("rel, line, is_comment", [
    ("a.lua", "--[[ returns the cached value ]]--", True),
    ("a.lua", "--[[ note ]] -- more", True),
    ("a.lua", "--[[ note ]] return 1", False),
    ("a.sql", "/* totals */ -- per day", True),
    ("a.sql", "/* totals */ SELECT 1", False),
    ("a.php", "/* totals */ # per day", True),
    ("a.php", "/* totals */ #[Pure]", False),
    ("a.rs", "/* outer /* inner */ still comment */", True),
    ("a.rs", "/* outer /* inner */ */ let x = 1;", False),
    ("a.c", "/* static */ int run()", False),
])
def test_a_comment_after_a_block_comment_is_no_code(rel, line, is_comment):
    assert questions.comment(rel, line, [line], 1) is is_comment


def test_the_body_of_a_haskell_pragma_is_code():
    lines = ["{-# RULES", '"map/map" forall f g xs. map f (map g xs) = map (f . g) xs', "  #-}"]
    assert questions.comment("a.hs", lines[1], lines, 2) is False


def made_lane(tmp_path):
    root, home = tmp_path / "root", tmp_path / "lane"
    root.mkdir()
    (home / "count-open").mkdir(parents=True)
    (home / "count-open" / "files.tsv").write_text("", encoding="utf-8")
    (home / "LANE.json").write_text(json.dumps({"root": str(root), "state": "open", "held": False, "opened": "then"}), encoding="utf-8")
    return home


def test_close_with_a_page_that_has_no_file_name_says_so(tmp_path, capsys, monkeypatch):
    home = made_lane(tmp_path)
    monkeypatch.chdir(tmp_path)
    assert lane.main(["close", str(home), "--page", "."]) == lane.EXIT_FAILED
    assert "is a folder" in json.loads(capsys.readouterr().out)["error"]


def test_close_leaves_a_file_named_like_an_old_draft_alone(tmp_path, capsys):
    home = made_lane(tmp_path)
    (home / "CLOSE.md.tmp").write_text("mine", encoding="utf-8")
    assert lane.main(["close", str(home)]) == lane.EXIT_OK
    assert (home / "CLOSE.md.tmp").read_text(encoding="utf-8") == "mine" and (home / "CLOSE.md").is_file()


def test_bridge_prints_nothing_of_a_confirm_answer_it_cannot_read(monkeypatch, capsys):
    monkeypatch.setattr(bridge, "call", lambda *a, **k: {"confirmed": True, "lines": None})
    assert bridge.main(["index", "confirm", "a.py", "1", "words"]) == 4
    out = capsys.readouterr().out
    assert "CONFIRMED" not in out and "unexpected answer" in out


def test_a_list_file_with_old_mac_line_ends_is_still_split():
    assert [p for p, _ in prefetch.list_entries("repos/a/b\rrepos/c/d\r\nrepos/e/f")] == ["repos/a/b", "repos/c/d", "repos/e/f"]


def test_a_secret_folder_in_look_alike_letters_is_not_walked(tmp_path):
    (tmp_path / "\uff53\uff45\uff43\uff52\uff45\uff54\uff53").mkdir()                # "secrets" in fullwidth letters
    (tmp_path / "\uff53\uff45\uff43\uff52\uff45\uff54\uff53" / "config.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "config.py").write_text("x = 1\n", encoding="utf-8")
    assert packet.walk(tmp_path) == ["config.py"]


def test_an_old_stop_file_with_a_precise_time_is_not_taken_for_this_build():
    source = (SCRIPTS / "index.py").read_text(encoding="utf-8")                       # structural: the rule sits inside build_index
    rule = next(line.strip() for line in source.split("\n") if "STOP_SLACK_NS if" in line)
    started = 10_000_000_000

    def meant(left):
        return eval(rule[len("if "):-1], {"left": left, "started": started, "STOP_SLACK_NS": 2_000_000_000})   # noqa: S307
    assert meant(started) and meant(8_000_000_000) and not meant(started - 1_000_000_001)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
