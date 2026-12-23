"""packet.py --for slice|job: everything a job will need, fetched before it starts."""
import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

import direct_run

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import packet  # noqa: E402

STORE = '''"""Keeps parcels."""
LIMIT = 5


def tidy(name):
    """Trim a name."""
    return name.strip().lower()


def add_parcel(shelf, name):
    """Put one parcel on the shelf."""
    clean = tidy(name)
    if len(shelf) >= LIMIT:
        raise ValueError("full")
    shelf.append(clean)
    return shelf


def unrelated():
    return "nothing to do with parcels"
'''
DESK = '''from store import add_parcel


def receive(shelf, label):
    # the desk calls it once for each label
    return add_parcel(shelf, label)
'''
FILES = {
    "store.py": STORE,
    "desk.py": DESK,
    "weather.py": "def rain():\n    return 0\n",
    "tests/test_store.py": "import store\n\n\ndef test_other():\n    assert store.LIMIT\n\n\ndef test_full():\n    assert store.add_parcel([], 'A') == ['a']\n",
    "README.md": "# Parcels\n\nIntro.\n\n`add_parcel` refuses a sixth parcel.\n",
    "docs/weather.md": "Rain is measured daily.\n",
    "CHANGELOG.md": "# Changelog\n\n## 2.0\n\n- Shelves hold five.\n",
}
DAY = 86400


def write(root, files):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")


def commit(root, message, days_ago):
    when = f"{int(time.time()) - days_ago * DAY} +0000"
    env = {**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    who = ["-c", "user.name=Example", "-c", "user.email=dev@example.com", "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false"]
    if not (root / ".git").exists():
        subprocess.run(["git", "init", "-q", str(root)], check=True, env=env)
    subprocess.run(["git", "-C", str(root), *who, "add", "-A"], check=True, env=env)
    subprocess.run(["git", "-C", str(root), *who, "commit", "-q", "-m", message], check=True, env=env)


def project(tmp_path, brief, files=FILES):
    root = tmp_path / "repo"
    write(root, files)
    (tmp_path / "brief.md").write_text(brief, encoding="utf-8")
    return root


def fetch(tmp_path, capsys, *more):
    code = packet.main(["--root", str(tmp_path / "repo"), "--brief", str(tmp_path / "brief.md"), "--out", str(tmp_path / "PREFETCH.md"), *more])
    row = json.loads(capsys.readouterr().out)[0]
    text = (tmp_path / "PREFETCH.md").read_text(encoding="utf-8") if row["ok"] else ""
    return code, row, text


def section(text, title):
    """One section of a packet, without its heading, or an empty string."""
    found = text.split(f"\n## {title}", 1)
    return found[1].split("\n## ", 1)[0] if len(found) == 2 else ""


# ---- a slice: the code, who uses it, what it calls, its tests ----------------------------------------------------

def test_slice_shows_the_whole_function_who_uses_it_and_what_it_calls(tmp_path, capsys):
    project(tmp_path, "Allow six in store.py:13\n")
    code, row, text = fetch(tmp_path, capsys, "--for", "slice")
    assert code == 0
    named = section(text, "The code the brief names")
    assert "def add_parcel(shelf, name):" in named and "return shelf" in named
    assert "return add_parcel(shelf, label)" in section(text, "Who uses it")
    assert "the desk calls it once" in section(text, "Who uses it")      # a use with the lines around it, so it can be read
    assert "def tidy(name):" in section(text, "What it calls and reads")
    assert "weather" not in text
    assert row["uses"] == ["desk.py"]


def test_slice_puts_the_tests_that_call_the_function_first(tmp_path, capsys):
    many = {f"tests/test_a{i}.py": "import store\nassert store.LIMIT\n" for i in range(9)}
    project(tmp_path, "Allow six in store.py:13\n", {**FILES, **many})
    _, row, text = fetch(tmp_path, capsys, "--for", "slice")
    assert row["tests"][0] == "tests/test_store.py"
    tests = section(text, "Tests that already touch it")
    assert "def test_full():" in tests and "store.add_parcel([], 'A')" in tests


def test_slice_leaves_out_docs_and_history(tmp_path, capsys):
    root = project(tmp_path, "Allow six in store.py:13\n")
    commit(root, "Start", 3)
    _, _, text = fetch(tmp_path, capsys, "--for", "slice")
    assert "README.md" not in text and "Changelog" not in text and "## Recent history" not in text


def test_a_common_method_name_does_not_pull_in_unrelated_callers(tmp_path, capsys):
    files = {**FILES, "store.py": "def run():\n    return 1\n", "other.py": "def run():\n    return 2\n\n\nrun()\n", "uses.py": "import store\nstore.run()\n"}
    project(tmp_path, "Fix store.py:2\n", files)
    _, row, _ = fetch(tmp_path, capsys, "--for", "slice")
    assert row["uses"] == ["uses.py"]


def test_it_runs_as_the_guide_says_to_run_it(tmp_path):
    root = project(tmp_path, "The shelf says it is full too early.\n")
    env = {**os.environ, "PREFETCH_MODEL_DIR": str(tmp_path / "no-model")}
    done = subprocess.run([sys.executable, "-I", "-B", str(SCRIPTS / "packet.py"), "--root", str(root), "--brief", str(tmp_path / "brief.md"), "--for", "job"],
                          capture_output=True, encoding="utf-8", env=env)
    assert done.returncode == 0, done.stderr
    assert "def add_parcel" in (tmp_path / "PREFETCH.md").read_text(encoding="utf-8")


def test_without_for_the_packet_is_as_before(tmp_path, capsys):
    project(tmp_path, "Allow six in store.py:13\n")
    _, row, text = fetch(tmp_path, capsys)
    assert "## Who uses it" not in text and "uses" not in row


def test_the_same_code_in_another_file_is_shown(tmp_path, capsys):
    copy = "def add_box(shelf, name):\n    if len(shelf) >= LIMIT:\n        raise ValueError(\"full\")\n    return shelf\n"
    project(tmp_path, "Allow six in store.py:14\n", {**FILES, "boxes.py": copy})
    _, _, text = fetch(tmp_path, capsys, "--for", "slice")
    twins = section(text, "The same code elsewhere")
    assert "`boxes.py`" in twins and "if len(shelf) >= LIMIT:" in twins and "weather" not in twins


def test_a_method_of_something_else_is_not_shown_as_what_it_calls(tmp_path, capsys):
    files = {**FILES, "cache.py": "class Cache:\n    def get(self, key):\n        return key\n\n    def fetch(self):\n        return 1\n",
             "look.py": "import cache\n\n\ndef find(table, k):\n    cache.fetch()\n    return table.get(k)\n"}
    project(tmp_path, "Fix look.py:6\n", files)
    _, row, _ = fetch(tmp_path, capsys, "--for", "slice")
    assert row["calls"] == ["cache.py:5 fetch"]


def test_a_file_that_uses_two_named_things_is_listed_once(tmp_path, capsys):
    files = {**FILES, "both.py": "import store, weather\n\nstore.add_parcel([], 'a')\nweather.rain()\n"}
    project(tmp_path, "Change store.py:13 and weather.py:2\n", files)
    _, _, text = fetch(tmp_path, capsys, "--for", "slice")
    used = section(text, "Who uses it")
    assert used.count("`both.py`") == 1 and "weather.rain()" in used and "store.add_parcel" in used


def test_a_line_that_is_common_everywhere_is_not_called_the_same_code(tmp_path, capsys):
    many = {f"m{i}.py": f"def f{i}():\n    return os.path.join(base, name)\n" for i in range(12)}
    project(tmp_path, "Fix m0.py:2\n", many)
    _, _, text = fetch(tmp_path, capsys, "--for", "slice")
    assert "The same code elsewhere" not in text


def test_a_test_script_in_any_language_counts_as_a_test(tmp_path, capsys):
    project(tmp_path, "Allow six in store.py:13\n", {**FILES, "tests/run.sh": "python store.py add_parcel\n"})
    _, row, _ = fetch(tmp_path, capsys, "--for", "slice")
    assert "tests/run.sh" in row["tests"] and "tests/run.sh" not in row["uses"]


def test_a_place_outside_any_function_still_shows_who_loads_the_file(tmp_path, capsys):
    project(tmp_path, "Fix the note at store.py:1\n")
    _, row, _ = fetch(tmp_path, capsys, "--for", "slice")
    assert row["uses"] == ["desk.py"]


# ---- a whole job: also docs, history and how changes are written up -----------------------------------------------

def test_job_adds_the_docs_that_mention_it_and_how_changes_are_written(tmp_path, capsys):
    root = project(tmp_path, "Allow six in store.py:13\n")
    commit(root, "feat: hold parcels\n\nWhy: people asked.", 3)
    _, row, text = fetch(tmp_path, capsys, "--for", "job")
    docs = section(text, "Docs that mention it")
    assert "refuses a sixth parcel" in docs and "Rain" not in docs
    style = section(text, "How changes are written up here")
    assert "- Shelves hold five." in style and "feat: hold parcels" in style and "dev@example.com" not in style
    assert row["docs"] == ["README.md"]


def history_project(tmp_path, touched, noise):
    """add_parcel changed `touched` days ago and only unrelated() changed `noise` days ago."""
    root = project(tmp_path, "Allow six in store.py:13\n", {**FILES, "store.py": STORE.replace("raise ValueError(\"full\")", "return None")})
    commit(root, "Start", 900)
    write(root, {"store.py": STORE})
    commit(root, "fix: refuse a sixth parcel", touched)
    write(root, {"store.py": STORE.replace("nothing to do", "still nothing to do")})
    commit(root, "chore: reword", noise)
    return root


def test_history_looks_two_weeks_back_first(tmp_path, capsys):
    history_project(tmp_path, 9, 2)
    _, row, text = fetch(tmp_path, capsys, "--for", "job")
    past = section(text, "Recent history of it")
    assert "fix: refuse a sixth parcel" in past and "+        raise ValueError" in past
    assert row["looked_back_days"] == 14 and "Start" not in past


def test_history_widens_when_the_last_two_weeks_did_not_touch_it(tmp_path, capsys):
    history_project(tmp_path, 40, 2)
    _, row, text = fetch(tmp_path, capsys, "--for", "job")
    past = section(text, "Recent history of it")
    assert row["looked_back_days"] == 60 and "fix: refuse a sixth parcel" in past
    assert "chore: reword" in past and "still nothing to do" not in past    # listed, but its lines are not about this code


def test_files_that_usually_change_with_it_are_named(tmp_path, capsys):
    root = project(tmp_path, "Allow six in store.py:13\n")
    commit(root, "Start", 90)
    for n in range(3):
        write(root, {"store.py": STORE.replace("LIMIT = 5", f"LIMIT = {n}"), "weather.py": f"def rain():\n    return {n + 1}\n"})
        commit(root, f"change {n}", 50 - n)
    write(root, {"store.py": STORE})
    commit(root, "alone", 5)
    _, _, text = fetch(tmp_path, capsys, "--for", "job")
    assert "`weather.py` (3 of 4)" in section(text, "Files that usually change with it")


def test_a_folder_without_git_says_so_and_still_gets_a_packet(tmp_path, capsys):
    project(tmp_path, "Allow six in store.py:13\n")
    code, row, text = fetch(tmp_path, capsys, "--for", "job")
    assert code == 0 and row["looked_back_days"] is None
    assert "no Git history could be read" in section(text, "Recent history of it")


def test_history_runs_nothing_the_repository_configures(tmp_path, capsys):
    root = history_project(tmp_path, 9, 2)
    mark = tmp_path / "ran"
    tool = f'"{Path(sys.executable).as_posix()}" -c "open(r\'{mark.as_posix()}\', \'w\')"'
    (root / ".gitattributes").write_text("*.py diff=evil\n", encoding="utf-8")
    for key in ("diff.external", "diff.evil.command", "diff.evil.textconv", "core.fsmonitor", "core.pager"):
        subprocess.run(["git", "-C", str(root), "config", key, tool], check=True)
    code, _, text = fetch(tmp_path, capsys, "--for", "job")
    assert code == 0 and "fix: refuse a sixth parcel" in text
    assert not mark.exists()


def test_history_carries_no_email_addresses(tmp_path, capsys):
    root = history_project(tmp_path, 9, 2)
    write(root, {"store.py": STORE.replace("LIMIT = 5", "LIMIT = 6").replace('"full"', '"it is full"')})
    commit(root, "fix: say it is full\n\nBecause people asked.\n\nCo-Authored-By: Someone <someone@example.com>\nReported by other@example.com", 1)
    _, _, text = fetch(tmp_path, capsys, "--for", "job")
    assert "Because people asked." in text and "@example.com" not in text


def test_history_is_the_projects_own_even_inside_a_git_hook(tmp_path, monkeypatch, capsys):
    history_project(tmp_path, 9, 2)
    other = tmp_path / "other"
    write(other, {"store.py": "nothing\n"})
    commit(other, "wrong repository", 1)
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))
    _, _, text = fetch(tmp_path, capsys, "--for", "job")
    assert "fix: refuse a sixth parcel" in text and "wrong repository" not in text


def test_a_decorated_function_is_shown_with_its_decorators(tmp_path, capsys):
    project(tmp_path, "Fix shop.py:7\n", {**FILES, "shop.py": "import functools\n\n\n@functools.cache\n@staticmethod\ndef price(name):\n    return len(name)\n"})
    _, _, text = fetch(tmp_path, capsys, "--for", "slice")
    assert "@functools.cache" in section(text, "The code the brief names")


def test_the_brief_is_not_one_of_the_projects_docs(tmp_path, capsys):
    root = project(tmp_path, "unused\n")
    write(root, {"jobs/brief.md": "`add_parcel` should take six. See store.py:13\n"})
    code = packet.main(["--root", str(root), "--brief", str(root / "jobs/brief.md"), "--out", str(tmp_path / "P.md"), "--for", "job"])
    row = json.loads(capsys.readouterr().out)[0]
    assert code == 0 and row["docs"] == ["README.md"]


# ---- size: a narrow packet and a wide one, and nothing missing in silence ------------------------------------------

def test_narrow_and_wide_come_from_one_run_and_the_narrow_one_lists_what_it_left_out(tmp_path, capsys):
    users = {f"user{i:02}.py": f"from store import add_parcel\n\n\ndef go{i}(s):\n    return add_parcel(s, '{'x' * 150}')\n" for i in range(30)}
    project(tmp_path, "Allow six in store.py:13\n", {**FILES, **users})
    _, row, text = fetch(tmp_path, capsys, "--for", "slice", "--max-bytes", "5000", "--wide-bytes", "30000")
    wide = Path(row["wide"]).read_text(encoding="utf-8")
    assert len(text.encode()) <= 5000 < len(wide.encode()) <= 30000
    assert "return shelf" in text                                           # the named code is never what gives way
    assert "## Not included" in text and "who uses it:" in text
    assert "go29" in wide
    assert "def tidy" in text and "test_full" in text                       # every section keeps its best item


def test_no_wide_packet_when_nothing_was_left_out_and_an_old_one_goes(tmp_path, capsys):
    project(tmp_path, "Allow six in store.py:13\n")
    old = tmp_path / "PREFETCH.wide.md"
    old.write_text(packet.MARKER + "\nold\n", encoding="utf-8")
    _, row, _ = fetch(tmp_path, capsys, "--for", "slice")
    assert row["wide"] == "" and not old.exists()


def test_a_file_that_is_not_a_packet_is_never_replaced_by_the_wide_one(tmp_path, capsys):
    project(tmp_path, "Allow six in store.py:13\n")
    mine = tmp_path / "PREFETCH.wide.md"
    mine.write_text("my notes\n", encoding="utf-8")
    code, row, _ = fetch(tmp_path, capsys, "--for", "slice")
    assert code == 1 and "not a packet" in row["error"] and mine.read_text(encoding="utf-8") == "my notes\n"


def test_a_secret_is_not_fetched_as_a_doc_or_a_user(tmp_path, capsys):
    project(tmp_path, "Allow six in store.py:13\n", {**FILES, "secrets/notes.md": "add_parcel hunter2\n", "credentials.py": "add_parcel('hunter2')\n"})
    _, _, text = fetch(tmp_path, capsys, "--for", "job")
    assert "hunter2" not in text


# ---- one wider packet from what a reader said was missing ----------------------------------------------------------

def answer(tmp_path, asked, status="needs_context"):
    (tmp_path / "answer.md").write_text(json.dumps({
        "status": status, "answer": "", "evidence": [], "proposed_edits": [], "uncertainties": [],
        "missing_context": [{"symbol_or_range": a, "reason": "to be sure"} for a in asked]}), encoding="utf-8")
    return str(tmp_path / "answer.md")


def test_what_a_reader_asked_for_is_added_to_the_next_packet(tmp_path, capsys):
    project(tmp_path, "Allow six in store.py:13\n")
    _, row, text = fetch(tmp_path, capsys, "--for", "slice", "--missing-from", answer(tmp_path, ["rain()", "docs/weather.md:1", "the `melt` function"]))
    named = section(text, "The code the brief names")
    assert "def add_parcel" in named and "def rain():" in named and "Rain is measured daily." in named
    assert "`melt`" in section(text, "Not found")                          # said plainly, so nobody asks a third time
    assert row["ok"]


def test_an_answer_that_asked_for_nothing_is_refused(tmp_path, capsys):
    project(tmp_path, "Allow six in store.py:13\n")
    code, row, _ = fetch(tmp_path, capsys, "--for", "slice", "--missing-from", answer(tmp_path, [], "complete"))
    assert code == 1 and "asked for nothing" in row["error"]


# ---- a brief in plain words ------------------------------------------------------------------------------------------

def test_a_brief_that_names_only_a_function_finds_its_file(tmp_path, capsys):
    project(tmp_path, "`add_parcel` should take a sixth parcel.\n")
    _, _, text = fetch(tmp_path, capsys, "--for", "slice")
    assert "def add_parcel(shelf, name):" in section(text, "The code the brief names")
    assert "found by the name in the brief" in text


def test_a_function_named_beside_a_file_is_fetched_too(tmp_path, capsys):
    files = {**FILES, "van.py": "class Van:\n    def pack(self, box):\n        return [box]\n", "case.py": "class Case:\n    def pack(self):\n        return 0\n",
             "crate.py": "class Crate:\n    def pack(self):\n        return 1\n"}
    project(tmp_path, "desk.py gives nothing back. Look in `Van.pack` and fix it.\n", files)
    _, row, text = fetch(tmp_path, capsys, "--for", "slice")
    named = section(text, "The code the brief names")
    assert "def receive(shelf, label):" in named and "def pack(self, box):" in named
    assert row["files"] == ["desk.py", "van.py"]                            # the class says which of the three it is


def test_a_brief_in_plain_words_is_searched_and_says_so(tmp_path, capsys, ):
    project(tmp_path, "The shelf says it is full too early when a parcel is put on it.\n")
    os.environ["PREFETCH_MODEL_DIR"] = str(tmp_path / "no-model")           # keywords alone, on every machine
    try:
        _, _, text = fetch(tmp_path, capsys, "--for", "slice")
    finally:
        del os.environ["PREFETCH_MODEL_DIR"]
    assert "def add_parcel(shelf, name):" in section(text, "The code the brief names")
    assert "names no file, so a search chose" in text


def test_many_slices_in_one_command_read_the_project_once(tmp_path, monkeypatch, capsys):
    import around
    root = project(tmp_path, "Allow six in store.py:13\n")
    lines = []
    for name, brief in (("a", "store.py:13"), ("b", "desk.py:6"), ("c", "weather.py:2")):
        (tmp_path / f"{name}.md").write_text(f"Fix {brief}\n", encoding="utf-8")
        lines.append(json.dumps({"root": str(root), "brief": str(tmp_path / f"{name}.md"), "out": str(tmp_path / f"{name}-packet.md"), "for": "slice"}))
    (tmp_path / "list.jsonl").write_text("\n".join(lines), encoding="utf-8")
    made = []
    real = around.Project
    monkeypatch.setattr(around, "Project", lambda *a: made.append(1) or real(*a))
    assert packet.main(["--list-file", str(tmp_path / "list.jsonl")]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert len(made) == 1 and rows[0]["uses"] == ["desk.py"] and rows[1]["calls"] == ["store.py:10 add_parcel"]


def test_a_file_that_changed_between_two_slices_is_read_again(tmp_path):
    root = project(tmp_path, "Allow six in store.py:13\n").resolve()
    batch = packet.Batch()
    item = packet.check_item({"root": str(root), "brief": str(tmp_path / "brief.md"), "out": str(tmp_path / "P.md"), "commands": [], "span": 30, "max_bytes": None,
                              "tests": list(packet.DEFAULT_TESTS), "for": "slice"})
    clock = lambda: __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
    assert packet.make_packet(0, item, clock, batch)["ok"]
    write(root, {"store.py": "import os\n\n\n" + STORE})
    assert packet.make_packet(0, item, clock, batch)["ok"]
    named = section((tmp_path / "P.md").read_text(encoding="utf-8"), "The code the brief names")
    assert "   10  def add_parcel" not in named and "   13  def add_parcel" in named


def test_keywords_only_loads_no_model(tmp_path, monkeypatch, capsys):
    import meaning_packet
    monkeypatch.setattr(meaning_packet, "default_models", lambda: (_ for _ in ()).throw(AssertionError("a model was looked for")))
    project(tmp_path, "The shelf says it is full too early when a parcel is put on it.\n")
    code, _, text = fetch(tmp_path, capsys, "--for", "slice", "--keywords-only")
    assert code == 0 and "by keywords alone" in text


def test_a_setting_the_function_reads_is_shown(tmp_path, capsys):
    project(tmp_path, "Allow six in store.py:13\n")
    _, row, text = fetch(tmp_path, capsys, "--for", "slice")
    assert "LIMIT = 5" in section(text, "What it calls and reads") and "store.py:2 LIMIT" in row["calls"]


def test_options_that_need_for_are_refused_without_it(tmp_path, capsys):
    project(tmp_path, "Allow six in store.py:13\n")
    for extra in (["--wide-bytes", "50000"], ["--missing-from", "x.md"]):
        try:
            fetch(tmp_path, capsys, *extra)
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("not refused")


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
