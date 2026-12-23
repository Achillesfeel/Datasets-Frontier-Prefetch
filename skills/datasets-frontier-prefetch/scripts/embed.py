"""GPU helper for prefetch indexing : embed text fast, and tune itself on the machine it runs on.

Two things make it quicker than the first version, which padded every chunk to 512 tokens:
  - Buckets. A chunk is padded only to the next of 64, 128, 256 or 512 tokens, so short chunks cost less.
  - A token budget per batch. A batch of short chunks holds more of them, so the card's memory is used evenly.
On a card each (length, batch) shape is fixed, so the runtime compiles it once. The processor compiles nothing, so there
a batch holds only its real rows.

It needs numpy, onnxruntime and tokenizers, and an embedding model folder: see references/meaning-packets.md.
"""
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import meaning_packet as mp  # noqa: E402

BUCKETS = (64, 128, 256, 512)


class Gpu:
    def __init__(self, model, device="auto", pool="cls", max_tokens=512, token_budget=8192):
        import onnxruntime as ort
        from tokenizers import Tokenizer
        d, onnx = mp.model_dir(model)
        self.device = mp.fastest(model, pool)[0] if device == "auto" else device
        self.tok = Tokenizer.from_file(str(d / "tokenizer.json"))
        self.tok.no_padding()
        self.tok.enable_truncation(max_tokens)
        self.pad = self.tok.token_to_id("[PAD]") or self.tok.token_to_id("<pad>") or 0
        so = ort.SessionOptions()
        so.enable_mem_pattern = False
        so.log_severity_level = 3
        kind, _, n = self.device.partition(":")
        card = n.split(":")[0].strip()              # "dml:1:label" and "dml: +1" are card 1
        # The name in use is checked, so a choice kept by an earlier run is held to the same rule as one typed in.
        if self.device not in ("cpu", "cuda") and (kind not in ("cuda", "dml") or not card.removeprefix("+").isdecimal()):
            raise ValueError(f"unknown device {self.device!r}: use auto, cpu, cuda, cuda:N or dml:N")
        prov = (["CPUExecutionProvider"] if self.device == "cpu" else ["CUDAExecutionProvider", "CPUExecutionProvider"] if self.device == "cuda"
                else [("CUDAExecutionProvider" if kind == "cuda" else "DmlExecutionProvider", {"device_id": int(card)}),
                      "CPUExecutionProvider"])
        self.sess = ort.InferenceSession(str(onnx), so, providers=prov)
        self.fixed = self.sess.get_providers()[0] != "CPUExecutionProvider"
        if not self.fixed:
            self.device = "cpu"                     # the card did not load and the runtime fell back without a word
        self.dim = None                             # vector width, known after the first batch
        self.inputs = [i.name for i in self.sess.get_inputs()]
        self.pool, self.max_tokens, self.budget = pool, max_tokens, token_budget
        self.buckets = [b for b in BUCKETS if b < max_tokens] + [max_tokens]
        self.seconds = {"tokenise": 0.0, "card": 0.0}
        self.chunks = self.tokens = 0

    def _run(self, ids, length):
        batch = max(1, self.budget // length)
        out = []
        for i in range(0, len(ids), batch):
            part = ids[i:i + batch]
            real = len(part)
            rows = batch if self.fixed else real
            arr = np.full((rows, length), self.pad, dtype=np.int64)
            mask = np.zeros((rows, length), dtype=np.int64)
            for r, row in enumerate(part):
                arr[r, :len(row)] = row
                mask[r, :len(row)] = 1
            mask[mask.sum(1) == 0, 0] = 1           # an empty row still needs one token to attend to
            feed = {"input_ids": arr, "attention_mask": mask, "token_type_ids": np.zeros_like(arr)}
            hidden = self.sess.run(None, {k: v for k, v in feed.items() if k in self.inputs})[0]
            if self.pool == "cls":
                vec = hidden[:, 0, :]
            else:
                m = mask[:, :, None].astype(np.float32)
                vec = (hidden * m).sum(1) / np.maximum(m.sum(1), 1)
            vec = vec / np.maximum(np.linalg.norm(vec, axis=1, keepdims=True), 1e-9)
            out.append(vec[:real].astype(np.float16))
        return np.vstack(out)

    def _width(self):
        """The model's vector width, so an empty batch stacks with a full one."""
        if getattr(self, "dim", None) is None:
            try:
                dim = self.sess.get_outputs()[0].shape[-1]
            except (AttributeError, IndexError, TypeError):
                dim = None
            # A model may name its width instead of giving it: one empty row through the model tells.
            self.dim = dim if isinstance(dim, int) and dim > 0 else self._run([[]], self.buckets[0]).shape[1]
        return self.dim

    def embed(self, texts):
        """Vectors for the texts, in the order given."""
        if not texts:
            return np.zeros((0, self._width()), dtype=np.float16)
        t = time.perf_counter()
        ids = [e.ids for e in self.tok.encode_batch(list(texts))]
        self.seconds["tokenise"] += time.perf_counter() - t
        t = time.perf_counter()
        groups = {}
        for i, row in enumerate(ids):
            groups.setdefault(next(b for b in self.buckets if len(row) <= b), []).append(i)
        out = None
        for length, where in groups.items():
            vec = self._run([ids[i] for i in where], length)
            if out is None:
                out = np.zeros((len(texts), vec.shape[1]), dtype=np.float16)
            out[where] = vec
        self.seconds["card"] += time.perf_counter() - t
        self.dim = out.shape[1]
        self.chunks += len(texts)
        self.tokens += sum(len(r) for r in ids)
        return out


def card_memory():
    """(used, total) MB of the first NVIDIA card, or (None, None)."""
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=5)
        used, total = (int(x) for x in r.stdout.strip().partition("\n")[0].split(","))
        return used, total
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None, None
