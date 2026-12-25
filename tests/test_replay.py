"""benchmarks/replay.py on a small repo: what it counts, and that it never touches the repo it is given."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKET = ROOT / "skills" / "datasets-frontier-prefetch" / "scripts" / "packet.py"


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                          capture_output=True, encoding="utf-8", check=True).stdout


@pytest.fixture
def repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    for n, body in enumerate(("return a", "return a + 1", "return a + 2")):
        (repo / "price.py").write_text(f"def total(a):\n    {body}\n", encoding="utf-8", newline="\n")
        (repo / "test_price.py").write_text(f"from price import total\n\n\ndef test_total():\n    assert total(1) == {n + 1}\n",
                                            encoding="utf-8", newline="\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", f"change {n}")
    return repo


def replay(repo, out, *more, packet=PACKET):
    return subprocess.run([sys.executable, "-B", str(ROOT / "benchmarks" / "replay.py"), str(packet), str(out), str(repo),
                           "--args=--for,job", *more], capture_output=True, encoding="utf-8", timeout=120)


def result(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_it_counts_the_files_a_change_touched(repo, tmp_path):
    done = replay(repo, tmp_path / "out.json")
    assert done.returncode == 0, done.stderr
    found = result(tmp_path / "out.json")
    assert found["summary"]["commits"] == 2 and found["summary"]["failed"] == 0
    assert (found["summary"]["files needed"], found["summary"]["in packet"]) == (2, 2)
    assert [r["needed"] for r in found["rows"]] == [["test_price.py"]] * 2 and {r["repo"] for r in found["rows"]} == {"repo"}


def test_the_packet_is_built_from_the_commit_before(repo, tmp_path):
    seen = tmp_path / "seen.txt"
    spy = tmp_path / "packet.py"
    spy.write_text("import sys\nfrom pathlib import Path\nroot = Path(sys.argv[sys.argv.index('--root') + 1])\n"
                   f"with open({str(seen)!r}, 'a') as f: f.write((root / 'price.py').read_text().split()[-1] + '\\n')\n", encoding="utf-8")
    replay(repo, tmp_path / "out.json", packet=spy)
    assert seen.read_text().split() == ["1", "a"]                # newest commit first: the texts of changes 1 and 0


@pytest.mark.parametrize("breaks", [False, True], ids=["finishes", "is stopped"])
def test_it_never_touches_the_repo_it_is_given(repo, tmp_path, breaks):
    git(repo, "tag", "main", "HEAD~1")                           # a tag named like the branch
    git(repo, "config", "status.showUntrackedFiles", "no")
    git(repo, "update-index", "--assume-unchanged", "price.py")
    (repo / "price.py").write_text("my local edit", encoding="utf-8")
    (repo / "new.txt").write_text("my unsaved work", encoding="utf-8")
    head, branch = (repo / ".git" / "HEAD").read_bytes(), git(repo, "rev-parse", "refs/heads/main")
    done = replay(repo, (tmp_path / "no folder" if breaks else tmp_path) / "out.json")
    assert (done.returncode != 0) is breaks
    assert (repo / "price.py").read_text(encoding="utf-8") == "my local edit"
    assert (repo / "new.txt").read_text(encoding="utf-8") == "my unsaved work"
    assert (repo / ".git" / "HEAD").read_bytes() == head and git(repo, "rev-parse", "refs/heads/main") == branch


def test_same_as_replays_every_commit_of_the_earlier_result(repo, tmp_path):
    assert replay(repo, tmp_path / "one.json").returncode == 0
    assert replay(repo, tmp_path / "two.json", "--same-as", str(tmp_path / "one.json"), "--most", "1").returncode == 0
    assert [r["commit"] for r in result(tmp_path / "two.json")["rows"]] == [r["commit"] for r in result(tmp_path / "one.json")["rows"]]
