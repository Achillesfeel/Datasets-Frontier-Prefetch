# Twelve code questions

This benchmark asks one thing: is the expected line in the evidence? It puts twelve questions to a fixed copy of [Prefetch 1.7.0](https://github.com/Achillesfeel/prefetch/tree/aa5040fb8cb668f6bb3499e2491892052063fe65), 58 text files. A hit means the packet holds the right file, line number and full text of the line. It does not mean an answer is correct.

Measured on version 1.9.0 and not run again since, so later speed-ups are not in it. Three runs for each method.

| Method | Median for 12 questions | Hits at 8 kB | Hits at 24 kB |
|---|---:|---:|---:|
| Keywords only | **0.15 s** | 9/12 | 11/12 |
| Load the embedding model and index for each batch | 4.80 s | 9/12 | 11/12 |
| Reuse the live RAM index | 1.215 s | **10/12** | 11/12 |

On a tree this small, keywords only was fastest and needs no model. The live index took 5.53 s to open once, so it beats reloading the model from the second batch on.

## Run it

From the root of a checkout, fetch the fixed source once. It goes beside the checkout as `../prefetch-input`.

```sh
git clone https://github.com/Achillesfeel/prefetch.git ../prefetch-input
git -C ../prefetch-input checkout --detach aa5040fb8cb668f6bb3499e2491892052063fe65
python -I -B benchmarks/questions.py ../prefetch-input
```

This measures keywords and makes three packets of four questions each. Expect exit 0 and JSON with `"questions": 12`, a `keyword` entry and `"reader_packets": 3`. It needs no network, starts no agents and removes its temporary folder.

To add the two model rows, install the [local model and runtime](../skills/datasets-frontier-prefetch/references/meaning-packets.md#add-meaning-ranking) and put the model's folder in place of `MODEL`:

```sh
python -I -B benchmarks/questions.py ../prefetch-input --model MODEL
```

`cold` loads the model and builds a fresh index for each batch. `held` opens a live index, refreshes it before each batch and closes it after. Check that `stopped` is true.

`--device` applies to cold runs only. Use a name that `python -I -B skills/datasets-frontier-prefetch/scripts/meaning_packet.py --probe --model-dir MODEL` lists under `chunks_per_second`.

## Replay your own commits

[`replay.py`](replay.py) measures `packet.py` on past commits. It names one line a commit changed, builds the packet from the commit before, and counts how many of the other files that commit touched are in it. It starts no agents and needs no network.

```sh
python -B benchmarks/replay.py skills/datasets-frontier-prefetch/scripts/packet.py replay.json PATH_TO_YOUR_CLONE --args=--for,job
```

Your clone is only read: the replay happens in a temporary copy. Read `files needed` and `in packet`. To compare two versions, run the second with `--same-as replay.json`.

## What the numbers cover

- [Observed runs](observations.json): Windows, Python 3.12, BGE small English v1.5, DirectML and a GeForce RTX 5050. Other projects and machines will differ.
- The time includes starting Python and writing packets at both sizes, 8,000 and 24,000 bytes. The method order alternated. OS file caches can still be warm.
- New files in the fixed source can change the ranking. The questions and their expected lines are in [questions.py](questions.py).
- In a separate check, three Sonnet 5.5 readers at low effort answered the same questions from the 8,000-byte live packets. All twelve lines they cited exist in the packet and the source. A cited line can be a relevant one other than the expected one, and nobody graded every conclusion.
