# A live directory

Use a live directory when many questions or agents need the same tree. A holder keeps the text index in RAM and answers from it.

- Run commands from the skill folder. In a clone it is `skills/datasets-frontier-prefetch`. On Linux, use `python3` instead of `python`.
- Replace `project`, `LANE`, `COUNT` and `MODEL` with your own paths. Quote paths that contain spaces.
- Keep `LANE` and `COUNT` outside `project`. A lane inside the root gets a count but no held index.
- See [meaning-packets.md](meaning-packets.md) for the optional packages and local model.
- This feature never launches a reader. Sending a packet to a model is a separate decision and cost.

## Costs and authority

No step here spends model tokens. Local work still uses disk, RAM and processor time.

| Step | Authority | It worked when |
|---|---|---|
| Count | Read access to the tree | The report distinguishes verified copies from unchecked files |
| `open` | Owner's approval for a background process, storage and GPU use | `status` shows `held` and `live` as true |
| `--reserve` | Authority to reserve memory and prevent sleep | The `reserved` notes in `LIVE.json` show what took effect |
| Packets | Approval to write packets and use the GPU | `packets` holds output for your report |
| `status`, `compare` | Read access | You get one JSON object |
| `changed`, `check` | Lane access, as both can update the index | You get counts or verdicts |
| `close` | Lane owner only | `state` is `closed` and, for a held lane, `holder_stopped` is true |

## Count first

```bash
python -I -B scripts/count.py build project COUNT
python -I -B scripts/count.py report COUNT --depth 1
```

- The count needs no model. It hashes only eligible files that share a size with another file.
- It counts secret-looking names but never opens those files.
- "No known copy" does not prove a file is unique. Check the files themselves before deleting anything.

## Hot path

Start with a small subfolder as `project`, one report in `reports` and one finding. Broaden only after all three checks pass.

Open the lane and check it.

```bash
python -I -B scripts/lane.py open project LANE --note "parser check"
python -I -B scripts/lane.py status LANE
```

- Do not rely on the exit code. `open` can exit 0 with `held` false.
- **Count-only.** `held` is false. The lane has the opening count, so `changed`, `close` and a disk `check` still work. Live packets and `bridge.py` calls need a holder. Read `why_not_held`.
- **Held.** `held` is true. It records that the holder started at opening.
- **Live.** `live` is true. The holder answers now.
- Continue only when `held` and `live` are both true.

Build the packets.

```bash
python -I -B scripts/meaning_packet.py --live-index LANE/index --root project --reports-dir reports --out-dir packets --code-first --max-bytes 8000 --wide-bytes 24000
```

- A live batch refreshes once. Finish your edits first, and run the batch again after later edits.
- Open one packet and confirm a line from it before you add more reports.

```bash
python -I -B scripts/bridge.py LANE/index confirm "src/app.py" 12 "def main"
```

- Use a path relative to the root, with forward slashes.
- Read the printed verdict. The bridge exits 0 for both `CONFIRMED` and `NOT CONFIRMED`.
- A match can sit within three lines. Look for `on that exact line` when the line number matters.
- `CONFIRMED` proves the words are in the text the holder read. It does not prove the finding is right.
- The verdict ends with a note. `unchanged since it was indexed` means the file's size and modified time match the index. The holder then answers from the text it holds without reading the file again. See [Limits](#limits).

## Other live calls

```sh
python -I -B scripts/bridge.py LANE/index status
python -I -B scripts/bridge.py LANE/index refresh
python -I -B scripts/bridge.py LANE/index lines src/app.py 10 16
python -I -B scripts/bridge.py LANE/index find "parse_args"
python -I -B scripts/bridge.py LANE/index copies src/app.py
python -I -B scripts/bridge.py LANE/index ask "Which function reads the input?" --out answer.md
```

Use `--model MODEL` on open to select the local model explicitly. The default refresh interval is 60 seconds. Set `--every 0` for manual refreshes. Search results can lag pending edits. Confirm important lines again.

A lane manages `holder.py keep` for you. For a separately built index use `python -I -B scripts/holder.py keep PROJECT INDEX --model MODEL` in a dedicated terminal. Use `python -I -B scripts/bridge.py INDEX stop` to finish your standalone holder. Keep each index with one project and one writer.

## GPU and reservation

- The holder loads the model at start, then frees the GPU after 30 idle seconds. The index stays in RAM.
- The next packet, `ask` or new chunk reloads the model on demand.
- In `status`, `holder.card` names the device and `holder.card_held` shows whether the model is loaded.
- `--gpu-idle 120` waits longer before release. `--gpu-idle 0` keeps the model loaded, so ask first on a shared computer.
- `--reserve` asks Windows to lock the index pieces, pin memory and keep the computer awake. It does not lock the project.

```bash
python -I -B scripts/lane.py open project LANE --reserve --gpu-idle 120 --note "approved long run"
```

## A lane for a big run

The chat that conducts the run owns the lane. Agents inside the run do not open or close it.

For a large tree, you can build the index in stages before `open`. Repeat this command until it prints `finished`.

```bash
python -I -B scripts/index.py build project LANE/index --model MODEL --seconds 60
```

- Pass the same `--model MODEL` to `open`.
- Save findings as UTF-8, one per line, with tabs between path, line and quoted words.

```text
src/app.py	12	def main
```

After the run, list the changes and check the findings.

```bash
python -I -B scripts/lane.py changed LANE
python -I -B scripts/lane.py check LANE findings.tsv --out checked-a.tsv
```

A second chat with lane access can check the same findings, then either chat can compare.

```bash
python -I -B scripts/lane.py check LANE findings.tsv --out checked-b.tsv
python -I -B scripts/lane.py compare checked-a.tsv checked-b.tsv
```

- `check` exits 5 when any finding is not confirmed.
- Each `check` row records how it was checked, `holder` or `disk`. A `holder` verdict has the modified-time [limit](#limits).
- `compare` exits 0 for agreement and 6 for a difference.
- `compare` matches rows by path and line. All quotations at a location count, including repeated ones. Different wording, verdicts or exact-line flags produce a difference. The order of rows and the checker used do not matter.

Close only a lane you own. The script checks the root, not who you are.

```bash
python -I -B scripts/lane.py close LANE
```

- `close` writes `LANE/CLOSE.md` and stops the holder. It does not delete or move project files.

## When something fails

- **`held` is false.** Read `why_not_held`, then `index.log` or `holder.log` in the lane. Close the lane, fix the cause and open it again.
- **`held` is true but `live` is false.** Pause the batch. The holder may be restarting, so check `status` again.
- **`held` is false but `live` is true.** `close` will not stop this holder. The owner can run `python -I -B scripts/bridge.py LANE/index stop`.
- **Exit 3 from `lane.py`.** The lane is in the wrong state or a holder notice exists. Do not delete `LIVE.json` to get past it.
- **Exit 4 from `lane.py`.** The folder has no `LANE.json`.
- **Exit 7 from `open`.** The count failed. Read `count.log`.
- **Exit 7 from `close`.** The lane stays open. The owner must confirm the holder has ended before removing a stale notice.
- **Exit 3 or 4 from `bridge.py`.** Exit 3 means no live holder answers. Exit 4 means the holder refused the request.
- **Packages seem missing.** `-I` ignores user-site packages. Use a Python environment that contains the optional parts.

## Limits

- **Modified times.** `changed`, refresh, `confirm`, `lines` and a `check` through the holder compare size and modified time. They miss a same-size edit that keeps its old time, and a touched file can appear changed.
- **Stale text.** After such an edit the holder still holds the old text. `confirm` can print `CONFIRMED` for words the file no longer has. Read the file itself to verify. To re-index, close the lane and open a new lane folder. Reopening the same lane reuses the old record. A later save that changes the size or modified time also makes the holder read the file again.
- **Hashes.** Count hashes are reused when size and time match. They describe the last count, not the file now.
- **Root label.** `ROOT.sha256` hashes the resolved root path, not the contents. Moving the root requires a new index.
- **Unlabelled indexes.** Keep old ones for reporting only. Build a new index and never add the label by hand.
- **Exclusions.** The walk skips links, junctions, inaccessible entries and names with line breaks. The index also skips secret-looking names, skipped folders, unsupported types and oversized files.
- **Secrets.** Detection uses names. A secret inside an ordinary source file can enter the index.
- **Storage.** The index stores source text on disk and in RAM. Closing keeps the disk copy, and old text can remain after a file changes. Check `holder.ram_mb` in `status`, as nothing caps RAM.
- **Isolation.** Neither a lane nor a copied job is a sandbox.
- **Private files.** Keep `LIVE.json` private, as it holds the access token, port and root path. Never commit it, paste it or put it in a packet. Treat the whole lane as private too, because its logs, index and closing page can reveal paths or source text.
