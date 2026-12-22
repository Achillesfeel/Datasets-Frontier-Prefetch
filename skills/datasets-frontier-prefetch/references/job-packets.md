# Whole files for one job

Use this when the reader needs every line of a known set of files. For excerpts around the lines a brief names, use a [code packet](packets.md#code-packets). Choose one stable project and list only the files the reader may see. Review the contents first. [Prefetch's secret exclusions](packets.md#secrets) check names and cannot detect a key pasted into ordinary source.

Save a UTF-8 JSON list as `files.json`. Use paths relative to the project with forward slashes. Order determines the order in the packet.

```json
["src/limits.py", "tests/test_limits.py"]
```

From the Prefetch skill directory, `skills/datasets-frontier-prefetch` in a clone, give the command a new output folder outside the project. It refuses an existing folder.

```sh
python -I -B scripts/job_packet.py --root project --files files.json --out job --max-bytes 300000
```

On success the command exits 0 and prints one JSON summary with the file count, packet byte count and output path. The new folder contains three items.

- `packet.md` has a `### path` heading for each file, followed by lines numbered from 1. Each line number occupies at least five columns followed by two spaces. The packet uses UTF-8 and LF, omitting an initial byte order mark from each file.
- `src/` contains separate, byte-for-byte copies at the listed paths. Original line endings and byte order marks are preserved here.
- `manifest.json` records the SHA-256 of each copy under `files`, keyed by relative path. `packet_sha256` and `bytes` describe the exact bytes of `packet.md`.

Give [Bare Agents](https://github.com/Achillesfeel/Datasets-Frontier-Bare-Agents) the packet as the single reader input alongside your instructions. Keep the copies and manifest for checking the answer. Building this folder runs no models and grants no permission to send files or spend money.

## When the command stops

The default 300,000-byte limit includes headings, line numbers and line endings. A source file or the input list can be at most 1,000,000 bytes. The list must be non-empty and paths must be unique even ignoring case. Links, junctions, secret names, cache folders, non-regular files, binary data and invalid UTF-8 are refused.

On failure the command exits 2 and explains the problem on standard error. It never clips a file, publishes a partial packet or leaves new folders behind. Spell each path with the same upper and lower case as on disk. Links and junctions are refused in listed paths and as the project folder itself, but a link above the project, such as `/tmp` on macOS, is followed. Correct the list or split the job into smaller complete sets. Keep the source tree still while preparing the job and use a fresh directory for each run.
