"""Turn short texts into vectors with a small sentence model on this machine. No network. Used only by the memory service.

The model file is fetched and checked when the image is built (scripts/fetch_embedder.py). It is checked again before use,
so a vector always belongs to the model whose ID is stored beside it.
"""

from __future__ import annotations

import hashlib
import json
import os
import unicodedata
from pathlib import Path

import numpy as np

MODEL = json.loads(Path(__file__).with_name("embedder.json").read_text(encoding="utf-8"))
MODEL_ID = f"{MODEL['name']}@{MODEL['revision'][:12]}/{MODEL['files']['model.onnx']['sha256'][:12]}"


def _checked(folder: Path, name: str) -> bytes:
    data = (folder / name).read_bytes()
    if hashlib.sha256(data).hexdigest() != MODEL["files"][name]["sha256"]:
        raise ValueError(f"{name} is not the expected file")
    return data


class WordPiece:
    """The model's own tokenizer: lower case, no accents, longest known pieces first."""

    def __init__(self, vocabulary: str) -> None:
        self.ids = {word: i for i, word in enumerate(vocabulary.rstrip("\n").split("\n"))}

    def encode(self, text: str) -> list[int]:
        pieces = [p for word in self._words(text) for p in self._pieces(word)]
        return [self.ids["[CLS]"], *pieces[:MODEL["max_tokens"] - 2], self.ids["[SEP]"]]

    @staticmethod
    def _words(text: str) -> list[str]:
        spaced = []
        for char in text:
            kind = unicodedata.category(char)
            if char in "\t\n\r" or kind == "Zs":
                spaced.append(" ")
            elif kind[0] != "C" and char != "\ufffd":
                spaced.append(f" {char} " if _is_cjk(ord(char)) else char)
        out = []
        for char in unicodedata.normalize("NFD", "".join(spaced).lower()):
            kind = unicodedata.category(char)
            if kind == "Mn":
                continue
            symbol = kind[0] == "P" or (char.isascii() and not char.isalnum() and char != " ")
            out.append(f" {char} " if symbol else char)
        return "".join(out).split()

    def _pieces(self, word: str) -> list[int]:
        found, start = [], 0
        while start < len(word) <= 100:
            end = len(word)
            while end > start and (("##" if start else "") + word[start:end]) not in self.ids:
                end -= 1
            if end == start:
                break
            found.append(self.ids[("##" if start else "") + word[start:end]])
            start = end
        return found if start == len(word) else [self.ids["[UNK]"]]


def _is_cjk(code: int) -> bool:
    return any(a <= code <= b for a, b in (
        (0x4E00, 0x9FFF), (0x3400, 0x4DBF), (0x20000, 0x2A6DF), (0x2A700, 0x2B73F), (0x2B740, 0x2B81F), (0x2B820, 0x2CEAF), (0xF900, 0xFAFF), (0x2F800, 0x2FA1F)))


class Embedder:
    """The loaded model. Vectors have unit length, so a dot product is the cosine similarity."""

    def __init__(self, folder: Path) -> None:
        os.environ["ORT_DISABLE_TELEMETRY"] = "1"  # read once, when the library loads; its official builds report home otherwise
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = options.inter_op_num_threads = 1
        options.enable_cpu_mem_arena = False
        self.session = ort.InferenceSession(_checked(folder, "model.onnx"), options, providers=["CPUExecutionProvider"])
        self.tokenizer = WordPiece(_checked(folder, "vocab.txt").decode("utf-8"))

    def embed(self, text: str) -> np.ndarray:
        """One text at a time: 8-bit scaling depends on the whole batch, and a vector must depend on its text only."""
        ids = np.array([self.tokenizer.encode(text)], dtype=np.int64)
        hidden = self.session.run(None, {"input_ids": ids, "attention_mask": np.ones_like(ids), "token_type_ids": np.zeros_like(ids)})[0]
        mean = hidden[0].mean(axis=0)
        return (mean / np.linalg.norm(mean)).astype("<f4")
