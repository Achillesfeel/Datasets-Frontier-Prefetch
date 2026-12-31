# Whole files for one job

Use this when the model that will read the packet needs every line of a known set of files. For excerpts around the lines a brief names, use a [code packet](packets.md#code-packets). For who uses the code, its tests, docs and history, use [`packet.py --for`](packets.md#everything-a-job-needs). A Bare Agents workflow takes both: the whole files here, and that packet as its `context`. A hand-picked list answers only what is on it: a question about test coverage or callers gets a confident "not covered" when the test file or the CI workflow was left off, so list those too or use `packet.py --for job`. Choose one project and list only the files that model may see. Read each file first. If a file holds a password or key, leave it off the list. Prefetch refuses secret files [by name only](packets.md#secrets). It cannot see a key pasted inside an ordinary file. Do not change the project's files from that read until the command finishes.

Save a UTF-8 JSON list as `files.json` and pass its path to `--files`. Inside the list, use paths relative to the project with forward slashes. Spell each path with the same upper and lower case as on disk. Order determines the order in the packet.

```json
["src/limits.py", "tests/test_limits.py"]
```

From the Prefetch skill directory, `skills/datasets-frontier-prefetch` in a clone, give the command a new output folder outside the project. It refuses an existing folder.

```sh
python -I -B scripts/job_packet.py --root project --files files.json --out job --max-bytes 300000
```

`project` and `job` are stand-ins. Replace `project` with the path to your project folder and `job` with the path for the output folder. If the shell cannot find `python`, use `python3`.

On success the command exits 0 and prints one JSON summary with the file count, packet byte count and output path. The new folder contains three items.

- `packet.md` has a `### path` heading for each file, followed by lines numbered from 1. Each line number occupies at least five columns followed by two spaces. The packet uses UTF-8 and LF, omitting an initial byte order mark from each file.
- `src/` contains separate, byte-for-byte copies at the listed paths. With the example list and command above, the copy of `src/limits.py` is `job/src/src/limits.py`. Original line endings and byte order marks are preserved here.
- `manifest.json` records the SHA-256 of each copy under `files`, keyed by relative path. `packet_sha256` and `bytes` describe the exact bytes of `packet.md`.

Give [Bare Agents](https://github.com/Achillesfeel/Datasets-Frontier-Bare-Agents) `packet.md` as the only input for the model, alongside your instructions. Keep the copies and manifest for checking the answer: the manifest proves what the model was shown, and a Bare Agents workflow needs both. If you delete the copies because the project is still on disk, you are checking against the live files, which may have changed since the packet was built. One prompt file serves a whole one-shot batch, so a question added to `packet.md` changes its bytes: it no longer matches `packet_sha256`. Add the question to a copy and keep the original. Building this folder runs no models and grants no permission to send files or spend money.

## When the command stops

If the command fails it exits 2 and prints the reason on standard error. Correct the list, or split the job into smaller complete sets, then run it again. It never clips a file, publishes a partial packet or leaves new folders behind.

The limits:

- `packet.md` can be at most 300,000 bytes by default. `--max-bytes` changes this. The count includes headings, line numbers and line endings.
- Each source file can be at most 1,000,000 bytes. So can the list file.
- The list must be non-empty.
- No two paths may be the same, even ignoring upper and lower case.

The command refuses:

- a link or junction in a listed path, or as the project folder. A link above the project, such as `/tmp` on macOS, is followed.
- a name that marks a secret (see [secrets](packets.md#secrets))
- a cache folder
- anything that is not an ordinary file
- a file that is not text: binary data or invalid UTF-8
