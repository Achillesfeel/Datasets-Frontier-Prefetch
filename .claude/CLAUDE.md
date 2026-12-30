# Working on Prefetch

These notes apply when working in this checkout. The installed plugin carries its own SKILL.md and references.

This is the standalone Prefetch source. Start with [SKILL.md](../skills/datasets-frontier-prefetch/SKILL.md) for the user workflow and [the history](../docs/HISTORY.md) when a change touches an earlier fix. The script directory here is `skills/datasets-frontier-prefetch/scripts/`.

## Keep evidence useful

- Distinguish a packet of relevant excerpts from a complete file snapshot. Check a known relevant line, a missing result and a stale result. Read the original file before accepting a consequential claim.
- Reusing a saved index, running a holder and confirming a line on disk answer different questions. A lane may serve multiple readers. Respect its owner, scope and agreed lifetime.
- For a single structured answer, check the latest matching receipt before widening a packet. For a grouped job keep its inputs, manifest and return files together. See [the grouped protocol](../skills/datasets-frontier-prefetch/references/meaning-packets.md#grouped-questions).

## Check the change

Use `python -B -m pytest -q -rs -p no:cacheprovider tests` from this root. [Benchmark notes](../benchmarks/README.md) distinguish recorded observations from new runs. Keep private inputs and indexes outside the repository. This skill prepares evidence locally. Sending it to a model requires separate authority.

Check both manifests in `.claude-plugin/` and the actual installed skill paths when changing packaging. The optional companion is [Bare Agents](https://github.com/Achillesfeel/Datasets-Frontier-Bare-Agents). If the packet contract changes, test its consumer as well. The [combined project](https://github.com/Achillesfeel/Datasets-Frontier-Agent-Workflows) owns the shared research data.
