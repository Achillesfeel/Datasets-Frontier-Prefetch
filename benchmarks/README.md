# Twelve code questions

This small regression benchmark measures whether the expected line is in the evidence. It uses the unmodified [public Prefetch 1.7.0 source](https://github.com/Achillesfeel/prefetch/tree/aa5040fb8cb668f6bb3499e2491892052063fe65). New files in the tree can affect the ranking.

## Run locally

From the root of a Datasets-Frontier-Prefetch checkout, prepare the original source once. The clone goes beside the checkout as `../prefetch-input`. It fetches a public repository. The benchmark itself needs no network.

```sh
git clone https://github.com/Achillesfeel/prefetch.git ../prefetch-input
git -C ../prefetch-input checkout --detach aa5040fb8cb668f6bb3499e2491892052063fe65
python -I -B benchmarks/questions.py ../prefetch-input
```

The standard-library run measures keywords and creates three packets of four questions each. It launches no readers. Expect exit 0 and JSON with `"questions": 12`, a `keyword` entry and `"reader_packets": 3`. The run works in a temporary folder and removes it at the end. With a local BGE small model and its [runtime](../skills/datasets-frontier-prefetch/references/meaning-packets.md), add the two embedding modes.

```sh
python -I -B benchmarks/questions.py ../prefetch-input --model MODEL
```

Replace `MODEL` with the model's directory. The output gains two entries. `cold` loads the model and builds a fresh index for each batch. `held` reuses a live index: the run opens a temporary local lane, refreshes it before each held batch and closes it afterwards. Check that `stopped` is true in the output.

`--device` applies to cold runs only, and the holder chooses its own device. Try `--device dml:1` only if `python -I -B skills/datasets-frontier-prefetch/scripts/meaning_packet.py --probe --model-dir MODEL` lists that device under `chunks_per_second`. Keep the machine and input stable for comparisons.

## How to interpret the numbers

- At 8,000 bytes the live packets hit 10 of 12 targets. Cold embeddings and keywords hit 9. At 24,000 bytes every method hit 11 of 12. Speed and recall depend on the corpus, device and workload.
- [Observed runs](observations.json) used Windows, Python 3.12, BGE small English v1.5, DirectML and a GeForce RTX 5050. The source index held 58 text files and 241 chunks.
- Three alternating orders cover each method. Timing includes starting Python and writing packets at both sizes, 8,000 and 24,000 bytes. Opening the lane is recorded separately. A cold run loads the model and builds a fresh index. OS file caches can still be warm.
- The hit test checks the original file path, original line number and full text. All questions and their fixed line selectors are in [questions.py](questions.py). Ranks can differ between a live index and a one-off search.
- A separate live check on the same questions sent the 8,000 byte held packets to three Sonnet 5.5 readers at low effort. All twelve cited lines exist in the packet and in the live source. A citation can be a relevant line other than the target, so this is not 12 of 12 targets. This check did not grade every conclusion. No model responses or project files are included here.
