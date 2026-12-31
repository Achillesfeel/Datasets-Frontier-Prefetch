# Prefetch operations

Start with the [short guide](../SKILL.md). From this skill folder use `python -I -B scripts/NAME.py --help`. In a clone the skill folder is `skills/datasets-frontier-prefetch`. The examples below also work from another directory if you replace the skill path. Use local commands only on authorised data.

- One or two known reads are usually quicker directly.
- Use [whole files](job-packets.md) for a change to known text. This is a complete snapshot of each listed file with a hash manifest. A paired workflow creates this snapshot for you.
- Before a fix, a review or an agent's brief, [fetch everything the job needs](packets.md#everything-a-job-needs) in one command.
- For only the places a brief names, use a [code packet](packets.md). It holds excerpts around the named lines, so open the file for anything beyond them. For a broad overview, use a folder packet.
- For questions with unknown locations, use [meaning packets](meaning-packets.md). Try keywords first, as they need no model or index. Use a [live directory](live-directory.md) when repeated batches should reuse one embedding index held in RAM.
- For a small set of commits in a clone, use [local Git](local-git.md). Batch independent remote reads with the [GitHub helper](github-reads.md).
- A packet is source material. Check the coverage, freshness, permission boundary and content before use. A size warning does not start workers or approve spending.

## Script first

- Count, hash and check by script before any model reads. It costs no model reading and is often the answer. Give model readers only what is left.
- Write one script that does the whole read, then look at the result once. Many small tool calls each pay for the whole context again.
- Deduplicate the reading list by content before any model reads. In one tree of 135,609 files this excluded 28.7 of 33.9 GB from the read and left 21 folders for readers. Leave the original files in place.
- When an agent would open three or more files, a folder or a brief by hand, gather them first.
- When many agents need the same lookup, run it once with one script and hand every agent the result as a file.
- Avoid any search likely to run past two minutes. Whole-drive scans ran too long, and the index from `count.py` replaced them.
- Extend an index already built rather than starting again. A second single-thread hash of 18 GB repeated `count.py`'s work.
- Search live skill folders only. Archived `SKILL.md` copies flood searches (about 10,000 of about 13,225 on one disk).

## Everything for one job

```bash
python -I -B "scripts/packet.py" --root "<project>" --brief "<job>/BRIEF.md" --out "<job>/PREFETCH.md" --for job --command "python -m unittest tests.test_x"
```

- Use `--for slice` for a small, targeted change and `--for job` when the work also has to check the history, correct the docs and be written up.
- The brief may name a line, a function or nothing. [What each one fetches](packets.md#everything-a-job-needs)
- Give the packet to an agent in its prompt, or to a [Bare Agents](https://github.com/Achillesfeel/Datasets-Frontier-Bare-Agents) workflow in its `context` key.
- Build one wider packet for a `needs_context` answer with `--missing-from NAME.answer.md`. Stop there. For a runner-produced answer, keep it in its run folder and use it only if the latest matching `results.jsonl` receipt shows a successful run and an accepted contract. The [second-pass rules](packets.md#everything-a-job-needs) cover standalone human answers, recovered answers and older receipts.

## Meaning packet

Write one Markdown file per question in `reports/`. Each `reports/NAME.md` produces `packets/NAME.md`. Add `--wide-bytes` to also get `packets/wide/NAME.md`, a second packet at that byte size from the same search.

```sh
python -I -B scripts/meaning_packet.py --root project --reports-dir reports --out-dir packets --code-first --max-bytes 8000 --wide-bytes 24000
```

This uses the local model on the fastest device, usually the GPU. Add `--live-index LANE/index` to search an open holder instead, or `--keywords-only` to skip the model. Put reports and packets in the private folder described in [Safety](#safety). Read failed rows before continuing. Use [grouped questions](meaning-packets.md#grouped-questions) for several related lookups.

## Code packet

Without `--for`, `packet.py` holds only the places a brief names and the tests that mention those files.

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

A folder packet answers "what is this and what matters in it".

```bash
python -I -B "scripts/folder_packet.py" --out-dir packets "<folder 1>" "<folder 2>"
```

When this chat will read the packet itself, add `--max-bytes 60000` to the command above before you run it, because a chat carries what it reads on every later call. Then open `packets/<folder name>.md`. The default 300,000-byte packet lists a two-level tree and file types. It includes up to 2,500 bytes from each eligible text file until the packet fills. Check the headings and last line for clipped or omitted files.

When you give a folder packet to [another AI reader](#ask-a-reader), add this line to its prompt file:

> Say what you could not tell from the packet.

## Ask a reader

Give the reader a packet instead of tools to search with. On the same 12 repair jobs, Sonnet passed 58% from a 24,000-byte search packet at 2.5 US cents a run. As an agent that searched for itself it passed 50% at 2.3 to 2.9 times the cost, not counting a memory file those agents carried. The agent costs more because it re-reads its context at every step. With the exact code in the packet it passed 65% at 1.9 US cents, so a narrower packet is worth the effort for its cost alone. The report names twelve jobs but omits the attempt count per condition. The percentages are historical estimates and the gaps could be chance.

Prefetch launches no reader. The chat that launches the readers runs these scripts. The readers get the packet in their prompt and need neither this skill nor a tool.

If the task needs judgement, use `run_oneshot.py` from [Bare Agents](https://github.com/Achillesfeel/Datasets-Frontier-Bare-Agents). Ask the user for the model and the per-reader budget, then run `--plan` with both and show the user the plan. Launch a reader only after the user approves that plan. If Bare Agents is not installed, ask the user whether to install it or use [the plain command](#without-bare-agents).

- **One packet.** Use `--packet` with `--prompt-file`. For a single structured reply use `--contract`. Check the cited lines against the packet and current source. A job or slice can take the saved `needs_context` reply via `--missing-from`.
- **Grouped questions.** Use [`questions.py pack`](meaning-packets.md#grouped-questions) on the meaning packets. Omit `--contract` because the group returns an array. Keep the manifest and `JOB/out/results.jsonl`. Run `questions.py check PACKETS JOB --root PROJECT`. Use `--retry` with the checked result for a second group.

Drop any answer whose quote does not match and tell the user which ones. A matching quote can still support a mistaken conclusion. Recheck the behaviour. Launch a reader again only with the user's approval: a plan they approved that names the second pass and its allowance counts, and anything beyond it needs a new yes.

### Without Bare Agents

When Bare Agents is not installed and the user approves the model and the spend, the Claude Code command line can run one reader. Join the instructions and the packet into `prompt.md`. Keep every flag: each keeps something out of the reader's context.

```bash
claude -p --model haiku --tools "" --disable-slash-commands --strict-mcp-config --mcp-config '{"mcpServers":{}}' --setting-sources "" --system-prompt "You are a careful reader." --max-turns 1 --max-budget-usd 0.2 < prompt.md > answer.md
```

- In PowerShell 7.3 or later, pipe the prompt in: `Get-Content prompt.md -Raw | claude -p ... > answer.md`. Earlier versions strip the quotes, so use Git Bash there.
- Nothing here checks the start load, records the cost or saves a cut-off answer. Bare Agents does all three.
- With no command line, as in a claude.ai chat, read the packet in the chat.

### Get more from a reader

- **Size the packet in tokens, not megabytes.** Numbered code runs at about 2.4 bytes a token, and notes, tables and logs at about 1.7. Keep it under about 800,000 tokens for a model with a million-token window: about 2 MB of code or 1 MB of notes. In one run, 12 of 16 packets of notes at 2 MB were refused as too long.
- **Haiku can find things in a big packet.** It found 99 of 100 planted markers in packets of 0.5 to 2.3 MB of code. For pulling a lot of reading together, prefer Sonnet.
- **Work out the cost first** and put it in the plan.
- **Cap the answer's length in words.** A reader that runs out of budget is paid for and saves nothing.
- **Use two passes on a whole job.** The reader answers, a script runs the answer, and a second prompt carries what the script found.

## Keep a live project

1. Within the agreed scope, `lane.py open` writes a saved index in a [private folder](#safety) and starts a separate holder. Tell the user where the lane is, and record the owner, location and expected lifetime. If the tree already has an open lane you may use, share that one. Reuse a lane when the owner permits access and the tree and version match. Check `lane.py status` for both `held` and `live`. A count alone cannot answer a semantic query.
2. Ask `meaning_packet.py` for both widths or query `bridge.py` for a known line.
3. Run `lane.py changed` and `lane.py check` before using a finding. A current holder re-reads the file for confirmation. Search and change lists still depend on size and modified time. Use a finding only when `check` marks it `CONFIRMED` and `changed` does not list its file. Otherwise open that file and confirm the finding there first.
4. When the work that needed the lane is finished, run `lane.py close` on the lane you opened and on no other, unless the user asked to keep it open. Continue only when the output shows `state` `closed`. Without that the lane is still open, so show the user that output. An `error` beside `state` `closed` means the lane closed but the project could not be compared: show the user that too, and do not close it again. When the error says the holder has not stopped yet, check `lane.py status` and close your lane again only once the holder has gone. Read the closing page and report the added, changed and deleted files you did not expect.

See [live directory](live-directory.md) for the lower-level `count.py`, `index.py`, `holder.py` and `bridge.py` commands.

## Safety

Check the source root, reports, briefs and file lists before use. Keep reports, packets, other outputs, lane directories and indexes in a private folder outside the project. Private means only you can read it.

The [exclusions](packets.md#secrets) cover names such as `.env`, `*.pem`, `*.key`, `credentials*` and `token.json`, plus folders such as `credentials`, `.ssh`, `.aws`, `.gnupg` and `.kube` below the root. They do not redact the contents of reports, explicit inputs or ordinary source files. Inspect each packet before sharing it.

## GitHub reads

```bash
python -I -B "scripts/prefetch.py" --jq .state "repos/OWNER/REPO/pulls/NUMBER1" "repos/OWNER/REPO/pulls/NUMBER2"
```

`prefetch.py` runs `gh api` GET requests in parallel through the existing `gh` login.

- Results come back in input order by default. With `--jsonl`, rows arrive as they finish.
- Each failed request has its own row.
- `--paginate` fetches further pages.
- `--max-bytes` caps response size.
- `--deadline` sets when it stops. If the rate limit is spent, it waits only when the reset comes before the deadline.

What to do:

- Run the batch directly. See [GitHub reads](github-reads.md#read-a-batch) for what to do when `gh` is missing or logged out.
- Write the full `owner/repo` in every endpoint, and check each row before depending on it.
