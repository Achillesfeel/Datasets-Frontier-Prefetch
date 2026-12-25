"""Replay past commits, free: no model and no network. Name ONE changed line, build the packet from the parent commit,
and count how many of the other files the real change touched are in that packet.

  python -B benchmarks/replay.py PACKET.PY OUT.json REPO... [--most N] [--args=--for,job] [--same-as EARLIER.json | --skip EARLIER.json]

Each REPO is a local clone and is only read: the replay happens in a temporary copy of it, so your checkout and unsaved
work stay as they are. The packet never sees the later commit, because the copy's checkout is the parent.
"""
import argparse
import json
import re
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

CODE = {".py", ".js", ".cjs", ".mjs", ".ts", ".tsx", ".ps1", ".sh", ".go", ".rs"}
DOC = {".md", ".txt", ".rst"}


def git(repo, *a, ok=True):
    p = subprocess.run(["git", "-C", str(repo), *a], capture_output=True, encoding="utf-8", errors="replace")
    if ok and p.returncode:
        raise SystemExit(f"git {a[0]} failed in {repo}: {p.stderr[:300]}")
    return p.stdout


def kind(rel):
    p = Path(rel.lower())
    if p.name.startswith("test_") or "tests" in p.parts or p.stem.endswith(("_test", ".test", ".spec")):
        return "test"
    return "changelog" if p.name.startswith("changelog") else "code" if p.suffix in CODE else "doc" if p.suffix in DOC else "other"


def cases(repo, most):
    """Commits that change code and 1 to 12 other files that were already there."""
    found = []
    for sha in git(repo, "log", "--all", "--no-merges", "--format=%H").split():
        rows = [r.split("\t") for r in git(repo, "show", "--no-renames", "--format=", "--numstat", sha).splitlines() if r.count("\t") == 2]
        before = {r[2]: int(r[1]) for r in rows if r[1].isdigit()}
        state = dict(line.split("\t", 1)[::-1] for line in git(repo, "show", "--no-renames", "--format=", "--name-status", sha).splitlines() if "\t" in line)
        old = [f for f in before if state.get(f) == "M"]
        code = [f for f in old if kind(f) == "code"]
        others = [f for f in old if kind(f) in ("code", "test", "doc", "changelog")]
        if not code or not 2 <= len(others) <= 13:
            continue
        named = max(code, key=lambda f: before[f])
        hunk = re.search(r"^@@ -(\d+)", git(repo, "show", "-U0", "--no-renames", "--format=", sha, "--", named), re.M)
        if hunk:                                           # none for a file Git holds as binary
            found.append((sha, named, max(1, int(hunk[1])), [f for f in others if f != named]))
    step = max(1, len(found) // most)
    return found[::step][:most]


def replay(a, repo, same, used, rows, need, got, counts):
    """Every chosen commit of one repo: its packet, and which of the files it touched are in it."""
    chosen = [(r["commit"], *r["named"].rsplit(":", 1), r["needed"]) for r in same if r["repo"] == Path(repo).name] if same else [
        c for c in cases(repo, 10_000 if used else a.most) if c[0][:10] not in used]
    for sha, named, line, others in chosen if same else chosen[::max(1, len(chosen) // a.most)][:a.most]:
        git(repo, "checkout", "-q", "--detach", "--force", sha + "^")
        with tempfile.TemporaryDirectory() as job:
            brief = Path(job, "brief.md")
            brief.write_text((git(repo, "log", "-1", "--format=%s", sha) if a.vague else f"Change {named}:{line}") + "\n", encoding="utf-8")
            if a.vague and named not in others:
                others = [*others, named]
            start = time.time()
            p = subprocess.run([sys.executable, "-I", "-B", a.packet, "--root", repo, "--brief", str(brief), *a.args.split(",")] if a.args else [sys.executable, "-I", "-B", a.packet, "--root", repo, "--brief", str(brief)],
                               capture_output=True, encoding="utf-8", errors="replace")
            took = time.time() - start
            texts = [q.read_text(encoding="utf-8") for q in sorted(Path(job).glob("PREFETCH*.md"))]
        heads = ["\n".join(s for s in t.split("\n") if s.startswith("###")) for t in texts]
        told = [f for f in others if any(f"`{f}`" in t for t in texts[:1])]
        seen = [[f for f in others if f"`{f}`" in h] for h in heads] or [[]]
        counts["told"] += sum(f in told and f not in seen[0] for f in others)
        body = "\n".join(t.split("\n## Who uses it")[0].split("\n## What it calls")[0] for t in texts[:1])
        hit = any(int(m[1]) <= int(line) <= int(m[2]) for m in re.finditer(re.escape(f"`{named}`") + r" lines (\d+)-(\d+)", body))
        counts["exact"] += hit
        for f in others:
            need[kind(f)] += 1
            got[kind(f)] += f in seen[0]
            got[kind(f) + " wide"] += any(f in s for s in seen)
        rows.append({"repo": Path(repo).name, "commit": sha[:10], "named": f"{named}:{line}", "needed": others, "in_packet": seen[0],
                     "in_either": [f for f in others if any(f in s for s in seen)],
                     "bytes": [len(t.encode()) for t in texts], "seconds": round(took, 2), "error": "" if texts else p.stdout[-300:] + p.stderr[-300:]})


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("packet", help="the packet.py to measure")
    ap.add_argument("out", help="where the JSON result goes")
    ap.add_argument("repos", nargs="+", help="local clones to replay; only read")
    ap.add_argument("--most", type=int, default=25, help="commits per repo (default 25)")
    ap.add_argument("--args", default="", help="flags for packet.py, joined with commas: --args=--for,job")
    ap.add_argument("--vague", action="store_true", help="the brief is the commit's own title, not a line: the changed file must be found too")
    ap.add_argument("--same-as", help="replay exactly the commits of an earlier result")
    ap.add_argument("--skip", help="replay other commits than those of an earlier result")
    a = ap.parse_args()
    rows, need, got, counts = [], Counter(), Counter(), Counter()
    same = json.loads(Path(a.same_as).read_text(encoding="utf-8"))["rows"] if a.same_as else []
    used = {r["commit"] for r in json.loads(Path(a.skip).read_text(encoding="utf-8"))["rows"]} if a.skip else set()
    for repo in a.repos:
        # A forced checkout can destroy work that `git status` does not show, so it only ever happens in a copy.
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            copy = Path(tmp, Path(repo).resolve().name)
            git(repo, "clone", "-q", "--no-checkout", "--template=", str(Path(repo).resolve()), str(copy))
            replay(a, str(copy), same, used, rows, need, got, counts)
    total = sum(need.values())
    summary = {"args": a.args, "commits": len(rows), "files needed": total, "in packet": sum(got[k] for k in need),
               "in packet or wide": sum(got[k + " wide"] for k in need),
               "first changed line shown": counts["exact"],
               "named in the packet without their text": counts["told"],
               "by kind": {k: f"{got[k]} of {need[k]} (wide {got[k + ' wide']})" for k in sorted(need)},
               "whole job in packet": sum(len(r["in_packet"]) == len(r["needed"]) for r in rows),
               "median bytes": sorted(r["bytes"][0] if r["bytes"] else 0 for r in rows)[len(rows) // 2] if rows else 0,
               "median seconds": sorted(r["seconds"] for r in rows)[len(rows) // 2] if rows else 0,
               "failed": sum(bool(r["error"]) for r in rows)}
    Path(a.out).write_text(json.dumps({"summary": summary, "rows": rows}, indent=1), encoding="utf-8")
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
