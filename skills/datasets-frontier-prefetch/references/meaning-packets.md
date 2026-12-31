# Meaning packets

Use meaning packets when a plain-language report names no file. The script ranks project code against each report and writes one numbered packet per report. For a single job, [`packet.py --for job`](packets.md#everything-a-job-needs) runs the same search and adds the users, tests, docs and history of what it finds.

- Run every command from the skill folder. In a clone it is `skills/datasets-frontier-prefetch`.
- Use `python3` instead of `python` on Linux and macOS.
- Replace uppercase names with your own paths, and quote paths that contain spaces.
- Keep reports, packets and jobs outside the project. If they are inside it, a [live holder](#choose-one-off-or-live) searches reports and earlier packets as if they were project code. A one-off run leaves this run's reports and earlier packets out of its search.

## Know what needs authority

- **Free steps** are keyword packets, local meaning packets on the GPU or processor, a live holder, `--probe`, `pack`, `check` and the paired launcher's `--plan`. They make no paid model calls.
- **Ask first** before installing packages, downloading a model or launching agents. Launching sends packet code to a model and uses allowance.
- The scripts never download anything.

## Start with one report

Write one question in `REPORTS/one.md`, then run the smallest check.

~~~bash
python -I -B scripts/meaning_packet.py --root PROJECT --report REPORTS/one.md --out-dir PACKETS-trial --max-bytes 8000 --wide-bytes 24000
~~~

- Expect exit 0 and a row with `"ok": true`. `"method"` is `"keywords+meaning"` with a local model and `"keywords"` without one. `ran_on` names the device.
- Open the file named in `out` and confirm that it shows relevant code. A weak match can still return `ok`.
- Find the larger packet in `PACKETS-trial/wide`.

Keep each report well below `--max-bytes`. The packet holds the report too, and needs room for the code.

Broaden to a folder of reports once that packet shows the function or symbol the report asks about. If it does not, add a symbol name or a word from the code to the report and rerun in a new folder. The project is indexed once for all the reports in a run, so pass related reports together.

~~~bash
python -I -B scripts/meaning_packet.py --code-first --root PROJECT --reports-dir REPORTS --out-dir PACKETS --max-bytes 8000 --wide-bytes 24000
~~~

- Use `--code-first` for implementation questions only. It skips common tests, prose and configuration files.
- Leave it off when you want docs, settings or tests.
- A packet shows each source line once, with or without `--code-first`.
- The project is searched in chunks of 40 lines, each starting 30 lines after the last. A model reads only the first 512 tokens of a chunk, and the packet still shows all 40 lines.
- Data files (`.json`, `.jsonl`, `.csv`, `.tsv` and logs) and files over 400,000 bytes are never searched.
- Use a new, empty output folder for every run. A failed report never writes a new main packet, which is the packet outside `wide`. In a reused folder, an older packet can stay in its place and look current.

## Handle a failed row

Exit 1 means at least one report failed. The other packets still exist. Read `error` in each row with `"ok": false`.

| Error | Action |
|---|---|
| Report is empty | Write the question |
| No matching implementation keywords | Add a symbol name or drop `--code-first` |
| No matching keywords in the project (`"no_match": true`) | Add a symbol name or a word from the code |
| No implementation files | Check `--root` or drop `--code-first` |
| Report and code do not fit | Shorten the report or raise `--max-bytes` |
| Exists and is not a meaning packet | Choose a new output folder |

Retry only the failed report in a new folder.

~~~bash
python -I -B scripts/meaning_packet.py --root PROJECT --report REPORTS/failed.md --out-dir PACKETS-retry --max-bytes 8000 --wide-bytes 24000
~~~

The fixed packet stays in `PACKETS-retry`. `pack` reads one folder, so pack `PACKETS-retry` as its own job with a new `JOB` name. Use `PACKETS-retry/wide` for its second pass.

Exit 2 means the script refused the input. Fix the message it prints before you run again.

## Add meaning ranking

Meaning ranking is optional. It needs Python packages and a local ONNX embedding model. Get approval, then install one runtime in a separate Python environment.

- **Windows graphics card**

  `python -m pip install numpy tokenizers onnxruntime-directml`

  About 20 MB. It needs no separate driver kit, and it worked on a 50-series NVIDIA card where older CUDA builds may not.
- **NVIDIA card with CUDA ready**

  `python -m pip install numpy tokenizers onnxruntime-gpu`
- **Processor only**

  `python -m pip install numpy tokenizers onnxruntime`

The model folder needs `tokenizer.json` and either `model.onnx` or `onnx/model.onnx`. `BAAI/bge-small-en-v1.5` (133 MB) is a good first model. If no such folder exists yet, ask the user to download the model's ONNX files into `MODEL`, or to approve your download command. Use that environment's Python to probe it.

~~~bash
python -I -B scripts/meaning_packet.py --probe --model-dir MODEL
~~~

- Expect an empty `missing` list and a `fastest` device. Exit 0 alone does not prove that meaning ranking works.
- The probe saves its timing in the model folder. Run it again after hardware or runtime changes.

Test one report before a full batch.

~~~bash
python -I -B scripts/meaning_packet.py --root PROJECT --report REPORTS/one.md --out-dir PACKETS-meaning --model-dir MODEL --device auto --batch low --max-bytes 8000 --wide-bytes 24000
~~~

- Expect `"method": "keywords+meaning"`. Check `ran_on` for the device and `note` for any fallback.
- Choose `--device auto`, `cpu`, `cuda` or `dml:N`. Any other name exits 2. DirectML devices work only on Windows.
- With `auto`, a run leaves an NVIDIA card alone while another program keeps it 40% busy or more, such as a game. It uses the processor, and says so in `note`. To decide yourself in every script, set `PREFETCH_DEVICE` to the card's name, such as `dml:1`, or to `cpu`. A holder asks again each time it loads the model. On other cards the load is not known, so name `cpu` yourself. A sleeping card can take about a second to answer.
- A card that failed is tried again after a day. `--probe` tries it now.
- Let `--device auto` choose by timing. A laptop often lists its built-in graphics chip (`dml:0`) before its real card (`dml:1`).
- On a graphics card, leave `--batch` at `middle`, its default, or go lower. The largest batch was the slowest at every length, and filling the card's memory stalled it. Keep the card's memory under about three quarters full.
- Repeat `--model-dir` to merge several models. Add `@mean` to a folder whose model needs mean pooling.
- Missing parts cause a keyword fallback with a `note`, not a failed row. So does a model that fails while it runs, for example when the card runs out of memory.

### Tune it for your machine

`--batch` takes `low`, `middle` or `upper` (8, 16 or 32), or a number. It counts rows of 512 tokens, so 16 is 8,192 tokens a call. Shorter text is padded only to the next of 64, 128, 256 or 512 tokens, and more of it goes in one call.

One laptop with an 8 GB card gave these. Yours will differ. `--probe` finds the fastest device. It does not compare batch sizes. To do that, run [`index.py tune`](live-directory.md#tune-the-index) and read its 512-token rows: budgets of 4,096, 8,192 and 16,384 are `low`, `middle` and `upper`.

| Setting | What was loaded | Card memory | Speed |
|---|---|---|---|
| `low` to `middle` | One small model | about 1 GB | 95 chunks a second, against 10 on the processor |
| `middle` | One larger code model | about 1.7 GB | 33 a second, against 1.1 on the processor |
| `upper` | Three models | 6.3 GB | Ran well. Twice that filled the card and stalled it |

- **On a graphics card, small batches win.** `low` was the fastest for chunks of up to 128 and 256 tokens. At 512 tokens, the length packets use, `middle` beat it, and it is the default.
- **On the processor it is not the same.** In one run on chunks of up to 128 tokens, with other work going on, `--batch 1` was the fastest at 47 chunks a second. Sizes 4, 8 and 32 gave 8.8, 9.9 and 17.9. Time both ends before a long run.
- **Use the card for meaning work**, such as matching drafts to the docs they belong to: 226 reports against 6,163 chunks took 3 minutes. Counting and hashing are limited by the disk, so the card does not help there.

What `--probe` prints:

| Key | Meaning |
|---|---|
| `missing` | What stands between this machine and meaning ranking. Empty means it can run |
| `will_use` | Each model folder a run will merge, or `keywords only`. One name means one model, even if you expected two |
| `chunks_per_second` | The speed of every device that works |
| `fastest` | What `--device auto` will use. It is saved beside the model |

### Finding local models

The script looks for a model in this order:

1. The folder you pass with `--model-dir`.
2. The folder in `PREFETCH_MODEL_DIR`.
3. Model folders under `~/.cache/prefetch` and the search roots in `PREFETCH_MODEL_PLACES`.

Separate search roots with `;` on Windows or `:` on Linux, as in PATH.

The script merges `bge-small-en-v1.5` and `jina-embeddings-v2-base-code` when it finds both, without being asked. If only one is there it uses that one and does not warn you, so check the probe's `will_use` field after you move or clean up model folders.

### Reuse vectors between runs

Without `--vector-cache`, a one-off run that ranks by meaning embeds the whole project once per model. Add `--vector-cache DIR` when you will run the same project again, such as a trial report and then the full batch.

- `DIR` gets one file for each combination of model, device, `--batch` and runtime version. It holds vectors and digests, no project text or paths. Vectors can still hint at the code, so keep `DIR` as private as the project. Delete it at any time.
- Each row gains `vectors`, with the numbers `embedded` and `reused`.
- An unchanged project gets the same vectors back, so the ranking is the same. After an edit, a graphics card may round new vectors differently in the last digits, which could swap two chunks that are almost tied. The text in a packet always comes from the files on disk.
- Another model, device, `--batch` or runtime version starts its own file.
- It is refused with `--keywords-only` and `--live-index`, when no name is given for `DIR`, and when `DIR` is inside `--root`, where the vectors could be committed.

### What ranking found

One measured example: 54 real bugs, the reports stripped of every file name, 24,000-byte packets, a laptop with an 8 GB card.

| Ranking | Faulty line in the packet | A no-tools Haiku reader then named the right file and line |
|---|---:|---:|
| Keywords | 33 of 54 | 31 |
| Keywords and two models merged | 47 of 54 | 45 |
| The same, 60,000-byte packet | 51 of 54 | |

Those are from version 1.3. On 24 December 2026 the same 54 reports were run again, on a rebuilt copy of the code they came from. Compare these rows with each other, not with the table above.

| Ranking, 24,000-byte packets | Without `--code-first` | With it |
|---|---:|---:|
| Keywords | 37 of 54 | 48 of 54 |
| Keywords and one small model | 44 of 54 | 49 of 54 |

So for a bug in the code, `--code-first` did more than a model did. Two models with `--code-first` have not been measured.

In the first run, bge-small alone placed 41 and jina code 38. The two merged gave the best result measured, and two small models fit in 8 GB of card memory.

Readers almost never guessed: 2 wrong answers in 270. When the code was not in the packet they said so, which is what makes a second pass work. Ask for that in your own steps: end with `ANSWER: path:line` or `ANSWER: not in packet`. [Grouped questions](#grouped-questions) use `needs_context` for the same purpose.

## Choose one-off or live

- **One-off** is the normal behaviour. Each run reads the project, embeds it if a model is ready, and stores no project index. With `--keywords-only` it loads no model. If no report can get a packet, it embeds nothing.
- **One-off, repeated** adds `--vector-cache DIR`, with `DIR` outside the project. The first run embeds everything and later runs embed only new, changed or moved chunks. See [Reuse vectors between runs](#reuse-vectors-between-runs).
- **Live** uses `--live-index LANE/index` to ask a running holder. The holder refreshes once per command and uses its own single model. The refresh compares size and modified time, so see the [limits](live-directory.md#limits) for an edit that keeps both.

~~~bash
python -I -B scripts/meaning_packet.py --live-index LANE/index --root PROJECT --reports-dir REPORTS --out-dir PACKETS-live --code-first --max-bytes 8000 --wide-bytes 24000
~~~

- Leave out `--keywords-only`, `--model-dir`, `--device`, `--batch` and `--vector-cache`.
- The script exits 2 if the holder is not live, belongs to another root or is still refreshing after the holder's 240-second wait. It never falls back to a one-off run.
- Read [live directory](live-directory.md) before you start or repair a holder.

## Grouped questions

Keep the generated inputs, steps and receipts together. The checker rejects changed inputs or steps and mismatched packet names.

Use a fresh job and its own `JOB/out` for a grouped launch. Run `check` before you move or archive a job folder: with receipts that record their input, it refuses a folder that was moved or copied, because the receipts name the folder the run used. Keep completed answers. For an authorised retry, make a new job for the unfinished questions only. Use `--retry` for checked rows that request more context. Never copy an existing `out` folder into the new job. Prefetch 1.14.0 and earlier can accept a stale answer from a reused folder.

How `check` finds each batch's answer in `JOB/out/results.jsonl`:

- **Identified receipts.** Bare Agents 2.8.13 and later write `packet_path`, `run_id`, `prompt_sha256`, `answer_name`, `answer_sha256` and `answer_bytes`. The newest matching attempt must have succeeded. The checker compares the prompt and answer to the recorded values and rejects conflicting identities. Anything that cannot be tied to one attempt is `invalid`, a partial or mixed record included. Choose this route by fields present, never by version alone.
- **Name-based receipts.** Bare Agents 2.8.12 and earlier wrote `packet`, `answer` and `run_id` without the prompt and answer digests. Such a receipt cannot show that the prompt or the answer is the one that was sent and written. The grouped check requires exactly one matching success and a successful last attempt. It rejects conflicting packet locations or multiple candidate answers. It checks the packed inputs and any cited lines, but cannot establish the original answer bytes. The separate single-answer `--missing-from` route checks length when recorded. A same-length edit can still go undetected.

`check` says which route it used. `receipts` in its result starts with `digests`, `name only` or `mixed`, and the last two are also printed on standard error. The route is chosen for each batch: a batch that any receipt with the new fields is about is held to its digests, and a batch with only earlier receipts is matched by name as before. Treat a name-only match as weaker evidence and keep to one launch per job folder.

Fix failed rows first, because `pack` cannot see missing packets. Keep each job inside one project and permission boundary.

Pack only packets for implementation questions. Put reports about tests or docs in their own reports folder and build them into their own output folder, so `pack` never sees them. Read those packets yourself, because `check` gives exit 1 for any answer that cites tests or docs.

~~~bash
python -I -B scripts/questions.py pack PACKETS JOB --size 4
~~~

- Expect exit 0 and a `questions` count equal to the number of main packets in `PACKETS`, one per report with `"ok": true`. `JOB` must not already exist.
- Launch with `run_oneshot.py` from [Bare Agents](https://github.com/Achillesfeel/Datasets-Frontier-Bare-Agents): `--prompt-file JOB/steps.txt --packets-dir JOB/in --out-dir JOB/out`. Its [commands page](https://github.com/Achillesfeel/Datasets-Frontier-Bare-Agents/blob/main/skills/datasets-frontier-bare-agents/references/commands.md#grouped-questions) has the full line.
- Run it with the free `--plan` first, and check that against the job’s approval and remaining allowance. Leave out `--contract`: the generated steps set their own answer form.

Check the answers with the same `--root` you gave `meaning_packet.py`. The cited paths are relative to it.

~~~bash
python -I -B scripts/questions.py check "PACKETS" "JOB" --root "PROJECT" > "JOB/checked.json"
~~~

- `quote_checked` means the quote matches the packet and the current file. You still judge the conclusion.
- `needs_context` means the packet lacked the answer. Exit 0 can include these rows.
- `invalid` causes exit 1. Causes include a failed launch, malformed reply, changed packet or false quote.
- `non_code_citation` causes exit 1. The quote matches, but it cites a test, manual, comment or docstring, not implementation code.
- Exit 2 means the check could not run, often because launch results are missing.

Prepare one second pass if any rows say `needs_context`.

~~~bash
python -I -B scripts/questions.py pack "PACKETS/wide" "SECOND" --retry "JOB/checked.json"
~~~

- The check output can include source paths, quotes and answers. Keep both reports in their respective private job folders and use fresh output names. Save as UTF-8 with or without a byte order mark, or UTF-16 with a byte order mark.
- Run the launcher's free `--plan` for `SECOND` and check that the existing approval and remaining allowance cover it. If they do, launch it the same way as `JOB`: `--prompt-file SECOND/steps.txt --packets-dir SECOND/in --out-dir SECOND/out`. If they do not, stop and ask the user.

~~~bash
python -I -B scripts/questions.py check "PACKETS/wide" "SECOND" --root "PROJECT" > "SECOND/checked.json"
~~~

Stop after the second pass. `--retry` skips `invalid` rows, so recover those and any remaining questions directly. Search the project for a symbol from the report, open the source file and confirm the answer there.
