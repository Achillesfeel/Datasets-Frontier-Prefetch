---
name: datasets-frontier-prefetch
description: "Gather the files, code or GitHub data a job needs before work starts. Use to find the code behind a bug, pack known files, understand a folder, count a big tree, recheck a finding or prepare evidence for a checked patch. Skip it for one or two known reads, writing or step-by-step debugging. It prepares evidence and never starts agents."
---

# Prefetch

Gather evidence first. A mention of this skill approves no launch, spending, sharing or edits.

Why: a tool-using chat pays for its whole context again on every turn, so a job costs its turns times its context. Reading done by a script first costs no turns.

## Choose

- Read one or two known places directly.
- Pack whole known files with [`job_packet.py`](references/job-packets.md).
- Pack places named in a brief with [`packet.py`](references/packets.md).
- Find unnamed code with `meaning_packet.py --code-first`.
- Group code questions with `questions.py pack`, then run `questions.py check` on the answers. See [grouped questions](references/meaning-packets.md#grouped-questions).
- Survey a folder with `folder_packet.py`.
- Count a big tree with `count.py`. A missing hash leaves copy status unverified.
- Open a reusable RAM index with `lane.py open`. Use it only when `lane.py status` shows `held` and `live` true. With `held` false the lane has a count only. Add `--live-index LANE/index` to the meaning command for repeat searches. Finish a lane with `lane.py close`. See [live directory](references/live-directory.md).
- Use `bridge.py confirm` to re-read the cited file on disk. The search index can miss edits preserving both size and modified time. Restart older holders before relying on fresh confirmations.
- Use [local Git](references/local-git.md) for commit subjects in a clone.
- Batch three or more [GitHub reads](references/github-reads.md) with `prefetch.py`. Run the batch directly, and stop if every row fails with a login error.

## Run

The commands below are examples. Run them with this skill folder as the current folder, so `scripts/` is found. Replace `project`, `files.json`, `reports`, `packets` and `job` with full paths of your own.

```sh
python -I -B "scripts/job_packet.py" --root project --files files.json --out job
python -I -B "scripts/meaning_packet.py" --root project --reports-dir reports --out-dir packets --code-first --max-bytes 8000 --wide-bytes 24000 --keywords-only
```

- List project-relative paths in `files.json`, for example `["src/main.py"]`. For a search use one Markdown file per question in `reports/`.
- Name a new `job` folder outside the project. The command refuses an existing one.
- `--keywords-only` skips local embeddings. Drop it only when keywords miss the code. Each `reports/NAME.md` gives `packets/NAME.md` and `packets/wide/NAME.md`. Retry with the wide packet only when evidence is missing.

## Produce a checked patch

- Use `workflow.py` from [Bare Agents](https://github.com/Achillesfeel/Datasets-Frontier-Bare-Agents). It calls `job_packet.py` automatically.
- Run `plan` first. Execution needs explicit approval for data, model and spend.
- Proposals go to a new folder. Applying one needs separate approval.
- Use trusted checks only. Isolate any that run model-written code.

## Check

- Confirm each packet covers the task.
- Remove private material. [Secret screening](references/packets.md) checks names, not contents.
- Record launches, retries and receipt costs. Write "unknown" without a receipt.
- Match quotes to the current files on disk, then test behaviour.
- Before calling anything missing, say where you looked. Read every page of a listing, every branch and a packet's last line. See [GitHub reads](references/github-reads.md#before-calling-anything-missing).
- Read errors before retrying.
- Ask only for missing facts that block the job.

See the [full guide](references/full-guide.md) for setup and limits.
