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

The optional mode opens a temporary local lane, refreshes it before each held batch and closes it afterwards. Check that `stopped` is true in the output. Try `--device dml:1` only if the probe identifies that device on your machine. The holder chooses its own device. Keep the machine and input stable for comparisons.

## How to interpret the numbers

- [Observed runs](observations.json) used Windows, Python 3.12, BGE small English v1.5, DirectML and a GeForce RTX 5050. The source index held 58 text files and 241 chunks.
- Three alternating orders cover each method. Timing includes starting Python and writing both widths. Opening the lane is recorded separately. A cold run loads the model and builds a fresh index. OS file caches can still be warm.
- The hit test checks the original file path, original line number and full text. All questions and their fixed line selectors are in [questions.py](questions.py). Ranks can differ between a live index and a one-off search.
- At 8,000 bytes the live packets hit ten targets, cold embeddings and keywords hit nine. At 24,000 bytes every method hit eleven. Speed and recall depend on the corpus, device and workload.
- A separate live check on the same questions sent the smaller held packets to three Sonnet 5.5 readers at low effort. All twelve citations matched the packet and live source. A different relevant line can support an answer. This check did not grade every conclusion. No model responses or project files are included here.
