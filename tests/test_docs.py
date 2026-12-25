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
