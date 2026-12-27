"""Which photos look like some words ("a dog in the snow"), by the vectors that
``faces sort-photos`` keeps: the other half of the same CLIP model turns the words into
a vector too, and what shows them is near it.

The family site starts this file as a program of its own (homevideo.site.looks), with a
Python that has numpy and onnxruntime, which the site itself does without:

    python clip_words.py --state sort-state.npz --model DIR

DIR holds ``textual.onnx`` (ViT-B-32, OpenAI weights: the half that goes with the
``visual.onnx`` of sort-photos, from the same place) and ``bpe_simple_vocab_16e6.txt.gz``
(CLIP's word list, github.com/openai/CLIP). It answers a line of JSON for each line of
JSON: {"n": 1, "text": "a dog"} gets {"n": 1, "found": [[photo id, how near], ...]}, the
nearest first. It ends when nobody asks any more. Nothing goes out.

How near is said in standard deviations above the average photo: some words are
nearer to every photo than others, so the plain score means something else for each.
"""

from __future__ import annotations

import argparse
import gzip
import html
import json
import os
import re
import sys
import threading
from pathlib import Path

MODEL, WORDS = "textual.onnx", "bpe_simple_vocab_16e6.txt.gz"
ASK = "a photo of {}"  # how CLIP was used to being told what a picture shows
LEAST = 2.0  # nothing farther than this is answered
MOST = 4000  # photos answered, at most
LENGTH = 77  # tokens the model reads
IDLE = 30 * 60  # seconds without a question before this ends


class Tokens:
    """CLIP's words: letters joined pair by pair, the most common pairs first."""

    def __init__(self, path: Path):
        # (The model's own quirk: every byte stands as a letter that can be printed.)
        plain = [*range(ord("!"), ord("~") + 1), *range(ord("¡"), ord("¬") + 1), *range(ord("®"), ord("ÿ") + 1)]
        other = [b for b in range(256) if b not in plain]
        self.letters = {**{b: chr(b) for b in plain}, **{b: chr(256 + n) for n, b in enumerate(other)}}
        lines = gzip.decompress(Path(path).read_bytes()).decode("utf-8").split("\n")
        pairs = [tuple(line.split()) for line in lines[1:49152 - 256 - 2 + 1]]
        single = [self.letters[b] for b in [*plain, *other]]
        known = [*single, *(f"{c}</w>" for c in single), *("".join(p) for p in pairs)]
        self.ids = {word: n for n, word in enumerate(known)}
        self.rank = {pair: n for n, pair in enumerate(pairs)}
        self.start, self.end = len(known), len(known) + 1

    def word(self, word: str) -> list[int]:
        parts = [self.letters[b] for b in word.encode("utf-8")]
        parts[-1] += "</w>"
        while len(parts) > 1:
            pair = min(zip(parts, parts[1:]), key=lambda p: self.rank.get(p, len(self.rank)))
            if pair not in self.rank:
                break
            joined, i = [], 0
            while i < len(parts):
                two = tuple(parts[i:i + 2]) == pair
                joined.append("".join(pair) if two else parts[i])
                i += 2 if two else 1
            parts = joined
        return [self.ids[p] for p in parts]

    def __call__(self, text: str) -> list[int]:
        text = " ".join(html.unescape(text).lower().split())
        found = [n for word in re.findall(r"'(?:s|t|re|ve|m|ll|d)|[^\W\d_]+|\d|(?:[^\w\s]|_)+", text)
                 for n in self.word(word)]
        return [self.start, *found[:LENGTH - 2], self.end]


class Finder:
    def __init__(self, state: Path, model: Path, threads: int = 2):
        import onnxruntime as ort

        self.state, self.at = Path(state), None
        self.tokens = Tokens(model / WORDS)
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = threads
        self.session = ort.InferenceSession(str(model / MODEL), opts, providers=["CPUExecutionProvider"])

    def vector(self, text: str):
        """The words as a vector of length 1."""
        import numpy as np

        ids = self.tokens(text)
        rest = LENGTH - len(ids)
        given = {"input_ids": ids + [0] * rest, "attention_mask": [1] * len(ids) + [0] * rest}
        out = self.session.run(None, {i.name: np.array([given[i.name]], np.int32)
                                      for i in self.session.get_inputs()})[0][0]
        return out / np.linalg.norm(out)

    def photos(self):
        """(ids, vectors) as they are now: sort-photos adds the new ones."""
        import numpy as np

        st = self.state.stat()
        if self.at != (st.st_mtime_ns, st.st_size):
            with np.load(self.state) as z:
                self.ids, self.vectors = z["ids"], z["vectors"].astype(np.float32)
            self.at = (st.st_mtime_ns, st.st_size)
        return self.ids, self.vectors

    def find(self, text: str) -> list[list]:
        import numpy as np

        ids, vectors = self.photos()
        if not len(ids):
            return []
        near = vectors @ self.vector(ASK.format(text))
        near = (near - near.mean()) / (near.std() or 1.0)
        best = np.argsort(-near)[:MOST]
        return [[int(ids[i]), round(float(near[i]), 2)] for i in best if near[i] >= LEAST]


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--state", type=Path, required=True, help="the state file of faces sort-photos")
    p.add_argument("--model", type=Path, required=True, help=f"the folder with {MODEL} and {WORDS}")
    args = p.parse_args(argv)
    finder = Finder(args.state, args.model)
    print(json.dumps({"ready": True}), flush=True)
    ending = None
    for line in sys.stdin:
        if ending:
            ending.cancel()
        asked = json.loads(line)
        try:
            answer = {"n": asked["n"], "found": finder.find(asked["text"])}
        except (OSError, ValueError, KeyError) as exc:  # (the state is being written: the next one)
            answer = {"n": asked.get("n"), "error": str(exc)}
        print(json.dumps(answer), flush=True)
        ending = threading.Timer(IDLE, os._exit, (0,))
        ending.daemon = True
        ending.start()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
