# Prefetch operations

Start with the [short guide](../SKILL.md). From this skill folder use `python -I -B scripts/NAME.py --help`. In a clone the skill folder is `skills/datasets-frontier-prefetch`. The examples below also work from another directory if you replace the skill path. Use local commands only on authorised data.

- One or two known reads are usually quicker directly.
- Use [whole files](job-packets.md) for a change to known text. This is a complete snapshot of each listed file with a hash manifest. A paired workflow creates this snapshot for you.
- For a brief naming files or lines, use a [code packet](packets.md). It holds excerpts around the named lines, so open the file for anything beyond them. For a broad overview, use a folder packet.
- For questions with unknown locations, use [meaning packets](meaning-packets.md). Try keywords first, as they need no model or index. Use a [live directory](live-directory.md) when repeated batches should reuse one embedding index held in RAM.
- For a small set of commits in a clone, use [local Git](local-git.md). Batch independent remote reads with the [GitHub helper](github-reads.md).
- A packet is source material. Check the coverage, freshness, permission boundary and content before use. A size warning does not start workers or approve spending.

## Script first

- Count and check by script first. It costs no model reading and is often the answer.
- Do mechanical work before models. Count and hash first, then give model readers only what is left.
- Write one script that does the whole read, then look at the result once. Many small tool calls each pay for the whole context again.
- Avoid any search likely to run past two minutes. Whole-drive scans ran too long, and the index from `count.py` replaced them.
- Extend an index already built rather than starting again. A second single-thread hash of 18 GB repeated `count.py`'s work.
- Search live skill folders only. Archived `SKILL.md` copies flood searches (about 10,000 of about 13,225 on one disk).

## Meaning packet

Write one Markdown file per question in `reports/`. Each `reports/NAME.md` produces `packets/NAME.md`. Add `--wide-bytes` to also get `packets/wide/NAME.md`, a second packet at that byte size from the same search.

```sh
python -I -B scripts/meaning_packet.py --root project --reports-dir reports --out-dir packets --code-first --max-bytes 8000 --wide-bytes 24000 --keywords-only
```

Drop `--keywords-only` for local model discovery, or replace it with `--live-index LANE/index` for an open holder. Keep reports and outputs outside the project. Read failed rows before continuing. Use [grouped questions](meaning-packets.md#grouped-questions) for several related lookups.

## Code packet

```bash
python -I -B "scripts/packet.py" --root "<project>" --brief "<job>/BLOCK.md" --command "python -m unittest tests.test_x"
```

- `--root` is the folder the brief's paths belong to. Paths in the brief must resolve inside that root. The brief itself can live elsewhere.
- `--command` is a test or run command for the agent, copied verbatim. Repeat it for more.
- The packet is written as `PREFETCH.md` beside the brief. An earlier packet there is replaced; any other file is refused. Give `--out` to write it outside the project. For many briefs at once, pass `--list-file`.

It holds the commands, the numbered lines around each named line, and the test lines that mention each named file, under `--max-bytes` (default 24,000).

For an agent that can open files, put this line in its prompt. Replace `<job>` with the brief's folder, written as a path the agent can open.

> Read `<job>/PREFETCH.md` first: it holds the code and tests your brief names, with line numbers. Open a file only for what the packet lacks.

A reader with no tools cannot open the file. Give it the packet in its prompt and leave this line out. See [Ask a reader](#ask-a-reader).

## Folder packet

```bash
python -I -B "scripts/folder_packet.py" --out-dir packets "<folder 1>" "<folder 2>"
```

Open `packets/<folder name>.md`. The default 300,000-byte packet lists a two-level tree and file types. It includes up to 2,500 bytes from each eligible text file until the packet fills. Check the headings and last line for clipped or omitted files.

When this chat will read the packet itself, pass `--max-bytes 60000`. A chat carries what it reads on every later call.

In the steps, ask the reader to say what it could not tell from what it was shown. A folder packet answers "what is this and what matters in it".

## Ask a reader

Prefetch launches no reader. The chat that launches the readers runs these scripts. The readers get the packet in their prompt and need neither this skill nor a tool. Use [Bare Agents](https://github.com/Achillesfeel/Datasets-Frontier-Bare-Agents) to plan one if the task needs judgement. For a single packet, pass `--packet` and `--prompt-file` to its `run_oneshot.py`. Use `--plan` first with the approved model and per-reader budget. Groups return arrays, so leave out `--contract`. Check their quotes with `questions.py check`. Never treat a matching quote as proof of the interpretation.

## Keep a live project

1. Ask the user before you open a lane. `lane.py open` starts a holder process. It keeps an embedding index in RAM and runs until `lane.py close`. Name the model and the lane directory when you ask. After approval, run `lane.py open` with that model and a lane directory outside the project. Continue only when `lane.py status` shows `held` true and `live` true. With `held` false the lane has a count only.
2. Ask `meaning_packet.py` for both widths or query `bridge.py` for a known line.
3. Run `lane.py changed` and `lane.py check` before using a finding. A current holder re-reads the file for confirmation. Search and change lists still depend on size and modified time.
4. Close only the lane you own. Inspect its closing page. Keep the SSD data private.

See [live directory](live-directory.md) for the lower-level `count.py`, `index.py`, `holder.py` and `bridge.py` commands.

## Safety

Check the source root, reports, briefs and file lists before use. Keep outputs and indexes in a separate private directory.

The [exclusions](packets.md#secrets) cover names such as `.env`, `*.pem`, `*.key`, `credentials*` and `token.json`, plus folders such as `credentials`, `.ssh`, `.aws`, `.gnupg` and `.kube` below the root. They do not redact the contents of reports, explicit inputs or ordinary source files. Inspect each packet before sharing it.

## GitHub reads

```bash
python -I -B "scripts/prefetch.py" --jq .state "repos/OWNER/REPO/pulls/NUMBER1" "repos/OWNER/REPO/pulls/NUMBER2"
```

For commit metadata already in a clone, use [local Git](local-git.md) instead.

It runs `gh api` GET requests in parallel through the existing `gh` login, waits for a spent rate limit only when the reset fits the deadline, pages with `--paginate`, caps response size, stops at a deadline, and returns results in input order by default. With `--jsonl`, rows arrive as they finish. Each failed request has its own row.

- Run the batch directly. See [GitHub reads](github-reads.md#read-a-batch) for what to do when `gh` is missing or logged out.
- Write the full `owner/repo` in every endpoint, and check each row before depending on it.
