import unittest

import direct_run

import fnmatch
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import meaning_packet as mp


def test_x175_reports_folder_on_posix(tmp_path, monkeypatch, capsys):
    def put(rel, data=b"the average of the rows is wrong\n"):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return str(path)

    put("proj/app/report.py", b"def average(rows):\n    return sum(rows) / len(rows)\n")
    for name in ("bug.md", "bug.MD", "Notes.MD"):     # on Windows bug.MD only rewrites bug.md
        put(f"reports/{name}")
    for name in ("._bug.md", "._Notes.MD"):
        put(f"reports/{name}", b"\x00\x05\x16\x07")
    folder = tmp_path / "reports"
    real_glob, real_iterdir = Path.glob, Path.iterdir

    def posix_glob(self, pattern, **kw):              # letter case counts unless the caller says otherwise
        last = str(pattern).replace("\\", "/").rsplit("/", 1)[-1]
        return (p for p in real_glob(self, pattern, **kw)
                if kw.get("case_sensitive") is False or fnmatch.fnmatchcase(p.name, last))

    def posix_iterdir(self):                          # a case-sensitive folder lists both twins
        found = list(real_iterdir(self))
        if self == folder and "bug.MD" not in [p.name for p in found]:
            found.append(self / "bug.MD")
        return iter(found)

    monkeypatch.setattr(Path, "glob", posix_glob)
    monkeypatch.setattr(Path, "iterdir", posix_iterdir)

    def run(*args):
        try:
            code = mp.main(["--root", str(tmp_path / "proj"), "--out-dir", str(tmp_path / "out"),
                            "--keywords-only", "--jsonl", *args])
        except SystemExit as exc:
            code = exc.code
        out, err = capsys.readouterr()
        return code, sorted(json.loads(line)["report"] for line in out.splitlines()), err

    assert run("--reports-dir", str(folder))[:2] == (0, ["Notes.MD", "bug.md"])
    named = put("other/notes.md")
    assert run("--report", named, "--reports-dir", str(folder))[:2] == (0, ["bug.md", "notes.md"])
    code, _, err = run("--report", put("other/BUG.md"), "--reports-dir", str(folder))
    assert code == 2 and "letter case" in err
    code, _, err = run("--reports-dir", str(tmp_path / "gone"))
    assert code == 2 and "no reports found" in err and "cannot list" in err
    code, rows, err = run("--report", named, "--reports-dir", str(tmp_path / "gone"))
    assert (code, rows) == (0, ["notes.md"]) and "cannot list" in err
    composed = put("a/caf\u00e9.md")
    put("b/cafe\u0301.md")
    twins = ("--report", composed, "--reports-dir", str(tmp_path / "b"))
    assert run(*twins)[0] == 0                        # off macOS the two spellings are two names
    monkeypatch.setattr(sys, "platform", "darwin")
    code, _, err = run(*twins)
    assert code == 2 and "report names must be distinct" in err


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
