# How Prefetch learnt what to fetch

A bug report says a limit is wrong. If it names the line, Claude Code can read it directly. If it gives only the symptom, a reader has to find the code, work out who calls it and find a test that exercises it. A second reader can end up paying for the same search all over again.

Prefetch gathers that evidence once and puts it in a small file called a packet. Reusing it raised a harder question. **What can a reader trust when a file changes, an index falls behind or a second attempt fails?**

[Current skill](../skills/datasets-frontier-prefetch/SKILL.md) · [Release notes](../CHANGELOG.md) · [Recorded measurements](../benchmarks/README.md)

## From Bash to the first public release

The maintainer remembers staging Bash commands so their results would be ready when a reader needed them. The Claude Boost and Codex Boost experiments explored repeated reads and the cost of starting tools. The maintainer recalls a possible September start, but the surviving Git record gives no date for those experiments. [The earlier account](https://github.com/Achillesfeel/Datasets-Frontier-Agent-Workflows/blob/84c41325d40e154b2d7dc6414cae38fa00d1628d/docs/architecture.md#L3-L5) records the same uncertainty.

**28 November 2026** is the first public release date in the [preserved notes](https://github.com/Achillesfeel/Datasets-Frontier-Prefetch/blob/759cb3079c9d4ded275829e9aa9355999ff26b25/CHANGELOG.md#L566-L580). Version 1.0.0 batched read-only GitHub requests. Each request could have its own filter, and a batch could page through results, retry within limits and return completed rows as it went. A local Git recipe avoided going online for commit subjects already on disk.

The public repository catalogue records the first commit as `c8bee4db800ac49fbe20ac3479dc25ea14c050d3` and 1.0.1 as `76419424` later that day. Version 1.0.1 listed Bare Agents in the same marketplace. Prefetch gathers evidence for Claude Code. Running another reader is a separate decision.

## December 2026 · From a file name to a symptom

On 4 and 5 December the [original releases](https://github.com/Achillesfeel/Datasets-Frontier-Prefetch/blob/759cb3079c9d4ded275829e9aa9355999ff26b25/CHANGELOG.md#L507-L564) tackled three different starting points.

| What the reader knew | What changed |
|---|---|
| A path or line | **1.2.0** packed numbered source lines and nearby tests. A separate folder packet showed the tree, file sizes and as much text as would fit. |
| Only the symptom | **1.3.0** ranked code by keywords and optionally by meaning. It could prepare a wider packet during the same search. |
| Several questions about one tree | **1.4.0** counted likely copies, saved an index to disk and kept it available in RAM. **1.5.0** released the idle graphics card. **1.6.0** grouped opening, checking, comparing and closing into a lane. **1.7.0** made combining the two local models the default when both were installed. Version 1.3.0 already supported explicit merging. |

An early recommendation to use bigger batches on the graphics card lasted one release. Measuring again on the same card favoured the smallest batch. Later [tuning results](https://github.com/Achillesfeel/Datasets-Frontier-Prefetch/blob/4e1a97cbebcc33b3330c36c8a63980920d55d9c5/skills/datasets-frontier-prefetch/references/live-directory.md#L153-L170) explained why a fixed rule was unreliable. On one laptop the fastest budget was 4,096 tokens for short chunks and 8,192 for 512-token chunks. The largest budget was slowest at every length tested.

### When the right search matters more than another model

The 1.3 trial stripped file names from 54 bug reports. At 24,000 bytes, keywords put the faulty line in 33 packets. Adding two models raised that to 47. A reader then named the right file and line in 31 and 45 cases respectively.

On 24 December the same reports were tried on a **rebuilt source tree**. Preferring implementation files with `--code-first` raised keyword hits from 37 to 48. Adding a small model with that setting enabled raised the count to 49. Compare methods within each [source snapshot](https://github.com/Achillesfeel/Datasets-Frontier-Prefetch/blob/4e1a97cbebcc33b3330c36c8a63980920d55d9c5/skills/datasets-frontier-prefetch/references/meaning-packets.md#L153-L174). A hit measures what the packet contained. The reader can still draw the wrong conclusion.

### Trace the earlier code

The predecessor catalogue first lists `prefetch.py` at `c8bee4db`. On 4 December, `50883da8` added the code and folder packets, `2f887871` added meaning search and `775845fd` added counting, indexing, the holder and the bridge. On 5 December, `41fe95f3` added the lane command. These identifiers trace the earlier tree. See the release notes linked above for material available from this clone.

## What survived the move

The Git history in this standalone repository starts on 22 December with **1.9.0** at `23e6f32`. That commit preserved the [earlier changelog](https://github.com/Achillesfeel/Datasets-Frontier-Prefetch/blob/23e6f32ea01d349456c3c90f45da558352bcecb5/CHANGELOG.md#L13-L94), the MIT licence and the command names. Version 1.9.1 moved the skill from `skills/prefetch` to `skills/datasets-frontier-prefetch` at `70ccd21`.

The predecessor’s public catalogue lists **29 commits and 68 files**. Of those commits, 28 were on `main` and one belonged to an unmerged pull request. The 1.7.0 release notes are dated 5 December 2026. Two later merges brought the predecessor to `aa5040fb8cb668f6bb3499e2491892052063fe65` on **21 December**. That is the revision named in the import and the benchmark.

The catalogue gives us dates and identifiers. Neither this repository nor the paired history contains that earlier commit. The original code and test runs remain unverified. The 1.4.0 notes, for example, count 101 offline tests and explicitly exclude the index, holder and bridge from that suite.

The [twelve questions](../benchmarks/questions.py) and [nine timing records](../benchmarks/observations.json) survived. They measure 1.9.0 searching 58 text files from 1.7.0. Each method ran three times.

| Method | Median for 12 questions | Expected line at 8 kB | At 24 kB |
|---|---:|---:|---:|
| Keywords | 0.151 s | 9/12 | 11/12 |
| Reload the model and index | 4.800 s | 9/12 | 11/12 |
| Reuse the index in RAM | 1.215 s | 10/12 | 11/12 |

Opening the index once took 5.525 seconds. At those medians, two batches took 7.955 seconds with reuse and 9.600 seconds with reloading. Keywords remained fastest on this small tree. You can recalculate those figures here. Repeating the experiment requires the original input.

A [separate reader trial](https://github.com/Achillesfeel/Datasets-Frontier-Agent-Workflows/blob/84c41325d40e154b2d7dc6414cae38fa00d1628d/docs/evidence.md#what-a-warm-lane-bought) shows why setup time matters. Across three paired tasks, readers using an already open index took 126.569 seconds in total. Readers building their own took 179.303 seconds. Building and opening the shared index from scratch would bring its total to 511.826 seconds. Both reviewers scored the faster group lower overall. Those readers used the Python scripts outside Claude Code. With one comparison per task, the result tells us little about how often a faster answer will be a better one.

## What broke when the work was reused

### A correct quote could go stale

In 1.9.1 an edit could preserve both file size and modification time. The index missed the edit and could still confirm the old words. Version 1.9.2 (`a88b837`) changed confirmation to read the current file. The [regression test](https://github.com/Achillesfeel/Datasets-Frontier-Prefetch/blob/4e1a97cbebcc33b3330c36c8a63980920d55d9c5/tests/test_holder.py#L1392-L1404) changes `limit = 10` to `limit = 20`, restores the timestamp and requires the new quote to pass and the old one to fail. Search can still miss that edit.

### A saved index could lose work

Version 1.10.0 changed the order of writes. The index must record where it saved the vectors before marking the file complete. A [failed-save test](https://github.com/Achillesfeel/Datasets-Frontier-Prefetch/blob/4e1a97cbebcc33b3330c36c8a63980920d55d9c5/tests/test_save.py#L835-L860) keeps the manifest busy while 250 more files arrive, then checks the reopened index. Version 1.11.0 allowed only one writer per index. Version 1.12.2 preserved the old index when a missing drive made the project look empty.

The [detailed 1.10.0 notes](https://github.com/Achillesfeel/Datasets-Frontier-Prefetch/blob/759cb3079c9d4ded275829e9aa9355999ff26b25/CHANGELOG.md#L370-L480) also explain two speed gains. Removing repeated scans cut the time to report 5,000 identical copies in one folder from 7.1 seconds to 0.14. Trimming a packet with 1,000 matching tests fell from 3.6 seconds to 0.02. These are timings for individual operations. The notes omit the original fixtures and repeat counts.

### Closing a lane could affect another job

A lane records the project and the process holding its index in RAM. Version 1.13.1 could clear a notice after confirming the process had ended. Version 1.14.0 tightened ownership and protected the closing page. Version 1.15.0 locked opening and closing, and checked ownership before querying the holder too.

Two tests pin down the change. One [refuses to stop a holder belonging to another job](https://github.com/Achillesfeel/Datasets-Frontier-Prefetch/blob/4e1a97cbebcc33b3330c36c8a63980920d55d9c5/tests/test_lane.py#L2686-L2691). Another [checks the original bytes](https://github.com/Achillesfeel/Datasets-Frontier-Prefetch/blob/4e1a97cbebcc33b3330c36c8a63980920d55d9c5/tests/test_lane.py#L2965-L2970) after a project file is refused as the closing page. An exit code of 7 can mean the lane closed but the comparison failed. [Read the returned state](https://github.com/Achillesfeel/Datasets-Frontier-Prefetch/blob/4e1a97cbebcc33b3330c36c8a63980920d55d9c5/skills/datasets-frontier-prefetch/references/live-directory.md#L245-L247) before trying again.

## How much of a job fits in one packet?

Version 1.12.0 (`15ee416`) added `--for slice` and `--for job`. To test them, the team took 48 changes across four repositories, named one changed line and built a packet from the preceding commit. The question was how many **other files** the packet anticipated.

| Packet | Other changed files found |
|---|---:|
| Original | 31 of 149 |
| Slice with callers and tests | 44 of 149 |
| Job with documentation and history | 74 of 149 |
| Wider job packet | 80 of 149 |

Even the wider packet missed 69 files. With only a commit title, the comparison included the named file too. Keywords found 83 of 197 files in about 2 seconds per change at the median. Meaning search found 102 in about 24 seconds. [The replay notes](https://github.com/Achillesfeel/Datasets-Frontier-Prefetch/blob/4e1a97cbebcc33b3330c36c8a63980920d55d9c5/skills/datasets-frontier-prefetch/references/packets.md#L74-L81) explain the different totals. Some original repositories are private. Version 1.13.2 added [replay on your own history](../benchmarks/README.md#replay-your-own-commits).

The documentation lagged behind the code. Version 1.12.1 brought the two routes into the other guides. Version 1.13.0 restored advice on sizing packets and dividing a read into two passes. When `1da0859` shortened the changelog, the full earlier notes remained in Git at `759cb307`.

## The handoff in 1.15.2

[Standalone 1.15.1](https://github.com/Achillesfeel/Datasets-Frontier-Prefetch/commit/ec7c4420eb1a49365255b76be6f8085dc2d57692) recorded the recovered single-answer receipt rule in release #26. Version 1.15.2 keeps that work alongside the paired changes.

The [paired repository](https://github.com/Achillesfeel/Datasets-Frontier-Agent-Workflows/blob/84c41325d40e154b2d7dc6414cae38fa00d1628d/docs/architecture.md#source-history) took Prefetch 1.15.0 from `c1da3da`. The standalone guide then gained a [receipt rule at 4e1a97c](https://github.com/Achillesfeel/Datasets-Frontier-Prefetch/blob/4e1a97cbebcc33b3330c36c8a63980920d55d9c5/skills/datasets-frontier-prefetch/references/full-guide.md#L30-L33). Version 1.15.2 brings that rule together with the [Claude Code paths](https://github.com/Achillesfeel/Datasets-Frontier-Agent-Workflows/blob/84c41325d40e154b2d7dc6414cae38fa00d1628d/plugins/prefetch/skills/datasets-frontier-prefetch/SKILL.md#L10-L26) and separates two kinds of second pass.

- **One job or slice.** A reader can request missing evidence with a structured `needs_context` reply. Keep a runner’s answer in its original folder. For that answer, use `--missing-from` once if the latest matching receipt in `results.jsonl` records success and an accepted contract. Check the recorded digest when present. An older receipt with only a name and byte count cannot establish that the text is unchanged. [Standalone human replies and recovered answers](https://github.com/Achillesfeel/Datasets-Frontier-Prefetch/blob/4e1a97cbebcc33b3330c36c8a63980920d55d9c5/skills/datasets-frontier-prefetch/references/packets.md#L76) have separate checks.
- **Grouped questions.** The reader returns an array. Use `questions.py check` against the original packets and project. Use the checked result with `--retry` to pack the questions still missing evidence. [The grouped retry instructions](https://github.com/Achillesfeel/Datasets-Frontier-Prefetch/blob/4e1a97cbebcc33b3330c36c8a63980920d55d9c5/skills/datasets-frontier-prefetch/references/meaning-packets.md#L209-L229) keep this separate from the single-answer contract.

A [changed single answer](https://github.com/Achillesfeel/Datasets-Frontier-Prefetch/blob/4e1a97cbebcc33b3330c36c8a63980920d55d9c5/tests/test_around.py#L495-L515) and a [failed group retry](https://github.com/Achillesfeel/Datasets-Frontier-Prefetch/blob/4e1a97cbebcc33b3330c36c8a63980920d55d9c5/tests/test_questions.py#L879-L887) both invalidate earlier success. A wider packet grants no authority to launch another reader.

In Claude Code, resolve scripts from `${CLAUDE_SKILL_DIR}` or the folder holding this skill’s `SKILL.md`. In a standalone checkout that folder is `skills/datasets-frontier-prefetch`. For a Bare Agents workflow, give its `prefetch` field the absolute path to this installation’s `scripts/job_packet.py`. The target project and private output directory stay separate.

## Trace the evidence

The [shared measurements](https://github.com/Achillesfeel/Datasets-Frontier-Agent-Workflows/blob/84c41325d40e154b2d7dc6414cae38fa00d1628d/benchmarks/results.json) at `84c4132` collect the historical results. Look up `retrieval` for the nine timings, `localisation` for bug reports and commit replay, and `prefetch-timings` for individual operations. The [table guide](https://github.com/Achillesfeel/Datasets-Frontier-Agent-Workflows/blob/84c41325d40e154b2d7dc6414cae38fa00d1628d/benchmarks/README.md) identifies which results can be recounted. These entries describe the same runs reported here. Count them once.
