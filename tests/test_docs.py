"""Every link in the guides leads somewhere: the file exists, and so does the heading."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGES = [p for p in ROOT.rglob("*.md") if not {".git", "evals", "tests"} & set(p.relative_to(ROOT).parts)]
# [x](path "title"), [x](<path>), src="path", href="path", srcset="path" and [x]: path
LINK = re.compile(r"""\]\(<([^>]+)>|\]\(([^)\s<]+)|\b(?:src|href|srcset)="([^"]+)"|^\[[^\]]+\]:\s+(\S+)""", re.M)


def anchors(page):
    """The anchors GitHub gives a page's headings. A heading used twice gets -1, -2 and so on."""
    found, seen = set(), {}
    for title in re.findall(r"^#+ (.+)$", re.sub(r"```.*?```", "", page.read_text(encoding="utf-8"), flags=re.S), re.M):
        title = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", title)
        slug = re.sub(r"[^\w\- ]", "", title.strip().lower()).replace(" ", "-")
        seen[slug] = seen.get(slug, -1) + 1
        found.add(f"{slug}-{seen[slug]}" if seen[slug] else slug)
    return found


def broken(page):
    text = re.sub(r"```.*?```", "", page.read_text(encoding="utf-8"), flags=re.S)
    for link in LINK.findall(text):
        link = next(part for part in link if part).split(",")[0].split()[0]          # a srcset holds "file size, file size"
        if re.match(r"https?:|mailto:|data:", link):
            continue
        path, _, anchor = link.partition("#")
        target = (page.parent / path).resolve() if path else page
        if not target.exists():
            yield f"{page.relative_to(ROOT).as_posix()}: {link}: no such file"
        elif anchor and target.suffix == ".md" and anchor not in anchors(target):
            yield f"{page.relative_to(ROOT).as_posix()}: {link}: no such heading"


def test_every_link_in_the_guides_leads_somewhere():
    assert len(PAGES) > 5
    assert [b for page in PAGES for b in broken(page)] == []


def test_a_broken_link_is_found(tmp_path, monkeypatch):
    monkeypatch.setitem(globals(), "ROOT", tmp_path)
    page = tmp_path / "a.md"
    page.write_text("# One thing\n[ok](#one-thing) [gone](b.md) [bad](a.md#two)\n[t](c.md \"title\") [a](<d.md>)\n<img src=\"e.svg\">\n\n[r]: f.md\n",
                    encoding="utf-8")
    assert [b.split(": ")[1] for b in broken(page)] == ["b.md", "a.md#two", "c.md", "d.md", "e.svg", "f.md"]


# Three rewrites dropped working instructions from these pages, and each time they were put back by hand. Each line here
# is a lesson with a recorded reason (CHANGELOG.md, docs/HISTORY.md). To change one on purpose, change it here in the
# same commit and say why in the changelog.
LESSONS = {
    "SKILL.md": [
        "Fetch first, then work",
        "a tool-using chat pays for its whole context again on every turn",
        "Before the first edit, think through the steps you can already see coming",
        "Use the index only when `held` is true and `live` is true",
        "open a new lane directory of your own",
        "stop and run `gh auth status`",
        "Run heavy text ranking on the GPU",
        "always ask when it deletes a file",
        "Check each quote against the current file on disk",
        "Before calling anything missing, say where you looked",
        "A reader can only judge what the packet holds",
    ],
    "references/full-guide.md": [
        "Write one script that does the whole read",
        "Stop there.",
        "Drop any answer whose quote does not match",
        "Private means only you can read it",
    ],
    "references/live-directory.md": [
        "Keep one lane per tree",
        "Do not delete `LIVE.json` or `open.lock` to get past it",
        "Only the chat that owns the lane runs `close`",
    ],
    "references/meaning-packets.md": ["Anything that cannot be tied to one attempt is `invalid`", "Stop after the second pass"],
    "references/packets.md": ["They do not scan contents", "treat the packet as a head start, not as the whole truth"],
    "references/job-packets.md": ["A hand-picked list answers only what is on it"],
}


def test_recorded_lessons_are_still_in_the_guides():
    skill = ROOT / "skills/datasets-frontier-prefetch"
    missing = [f"{name}: {line}" for name, lines in LESSONS.items()
               for line in lines if line not in " ".join((skill / name).read_text(encoding="utf-8").split())]
    assert missing == [], "a recorded lesson is gone from the guides: " + "; ".join(missing)
