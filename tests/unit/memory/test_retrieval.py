"""Recall quality with the real sentence model, on small labelled synthetic layouts.

Needs the model files: `python scripts/fetch_embedder.py <folder>`, then set LUNA_EMBEDDER_DIR to that folder.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

import numpy as np
import pytest
import sklearn  # noqa: F401  on Windows its C++ runtime must load before onnxruntime's
from layouts import HELD_OUT, MORE_PAIRS, PAIRS, UNRELATED
from questions import HELD_OUT_QUESTIONS, MEMORIES, OFF_TOPIC, QUESTIONS

from luna_domain.memory import RECALL_THRESHOLD, layout
from luna_models.embed import MODEL, Embedder, WordPiece
from luna_platform.memory import MEANING_THRESHOLD

FOLDER = Path(os.environ.get("LUNA_EMBEDDER_DIR", "/opt/embedder"))
pytestmark = pytest.mark.skipif(not (FOLDER / "model.onnx").is_file(), reason="the sentence model is not here; see scripts/fetch_embedder.py")

# (text, token IDs) from the model's own tokenizer.json, read with the `tokenizers` package
REFERENCE = [
    ('invoice id identifier, issue date date', [101, 1999, 6767, 6610, 8909, 8909, 4765, 18095, 1010, 3277, 3058, 3058, 102]),
    ('Gr\xf6\xdfe (cm) number; \xdcn\xefc\xf6d\xe9 na\xefve caf\xe9', [101, 24665, 2080, 17499, 1006, 4642, 1007, 2193, 1025, 27260, 15743, 7668, 102]),
    ('\u0631\u0642\u0645 \u0627\u0644\u0641\u0627\u062a\u0648\u0631\u0629 text', [101, 1280, 29834, 22192, 1270, 23673, 29833, 25573, 29817, 29836, 17149, 19433, 3793, 102]),
    ('\u53d1\u7968\u53f7\u7801 identifier', [101, 100, 100, 100, 100, 8909, 4765, 18095, 102]),
    ('amount.usd% & #1 $ ^ `', [101, 3815, 1012, 13751, 1003, 1004, 1001, 1015, 1002, 1034, 1036, 102]),
    ('a\xa0b\u2003c\td e\u0301 \u200b', [101, 1037, 1038, 1039, 1040, 1041, 102]),
    ('\u201cquoted\u201d \u2013 dash \u2026 \u0130', [101, 1523, 9339, 1524, 1516, 11454, 1529, 1045, 102]),
    ('x' * 101, [101, 100, 102]),
    ('', [101, 102]),
]


CALIBRATION = PAIRS | MORE_PAIRS


@lru_cache
def model():
    return Embedder(FOLDER)


def embed(texts):
    return np.array([model().embed(t) for t in texts])


def similarities(pairs, others=()):
    """(newer files x earlier files): the first len(pairs) columns are the same reports in the same order."""
    earlier = [layout(a) for a, _ in pairs.values()] + [layout(a) for a, _ in others]
    return embed([layout(b) for _, b in pairs.values()]) @ embed(earlier).T


def judged(scores, count):
    same, wrong = scores[:, :count].diagonal(), scores.copy()
    np.fill_diagonal(wrong, -1)
    return same, wrong


def test_the_tokenizer_matches_the_reference():
    tokenizer = WordPiece((FOLDER / "vocab.txt").read_text(encoding="utf-8"))
    assert [tokenizer.encode(t) for t, _ in REFERENCE] == [ids for _, ids in REFERENCE]
    assert len(tokenizer.encode("word " * 900)) == MODEL["max_tokens"]


def test_the_threshold_fits_the_calibration_layouts():
    """It favours silence: one renamed report is missed rather than another report recalled."""
    scores = similarities(CALIBRATION)
    same, wrong = judged(scores, len(CALIBRATION))
    unrelated = embed([layout(u) for u in UNRELATED.values()]) @ embed([layout(a) for a, _ in CALIBRATION.values()]).T
    print(f"calibration: found {(same >= RECALL_THRESHOLD).sum()} of {len(same)}; same from {same.min():.3f}; other up to {wrong.max():.3f}; unrelated up to {unrelated.max():.3f}")
    assert (scores.argmax(axis=1) == np.arange(len(same))).all()
    assert (same >= RECALL_THRESHOLD).mean() >= 0.9 and max(wrong.max(), unrelated.max()) < RECALL_THRESHOLD


def test_layouts_the_threshold_has_never_seen():
    scores = similarities(HELD_OUT, CALIBRATION.values())
    same, wrong = judged(scores, len(HELD_OUT))
    print(f"held out: {dict(zip(HELD_OUT, same.round(3).tolist(), strict=True))}; other up to {wrong.max():.3f}; "
          f"found {(same >= RECALL_THRESHOLD).sum()} of {len(same)}, wrong {(wrong >= RECALL_THRESHOLD).sum()}")
    assert (scores.argmax(axis=1) == np.arange(len(same))).all()
    assert (same >= RECALL_THRESHOLD).mean() >= 0.8 and not (wrong >= RECALL_THRESHOLD).any()


@pytest.mark.parametrize("questions", [QUESTIONS, HELD_OUT_QUESTIONS], ids=["calibration", "held out"])
def test_a_question_finds_the_memory_that_answers_it(questions):
    """A small model misses some synonyms (VAT and tax), which is why search by words runs beside it."""
    names = list(MEMORIES)
    scores = embed(list(questions)) @ embed(list(MEMORIES.values())).T
    found = {q: names.index(right) in np.argsort(-row)[:3] and row[names.index(right)] >= MEANING_THRESHOLD for (q, right), row in zip(questions.items(), scores, strict=True)}
    print(f"questions: {sum(found.values())} of {len(found)} answered among the first three; missed: {[q for q, ok in found.items() if not ok]}")
    assert sum(found.values()) / len(found) >= 0.75


def test_a_question_about_something_else_finds_nothing():
    scores = embed(OFF_TOPIC) @ embed(list(MEMORIES.values())).T
    print(f"off topic up to {scores.max():.3f}")
    assert scores.max() < MEANING_THRESHOLD


def test_vectors_are_repeatable_and_unit_length():
    first = model().embed("invoice id identifier")
    model().embed("something much longer than the first text")
    assert (first == model().embed("invoice id identifier")).all() and abs(np.linalg.norm(first) - 1) < 1e-5 and first.shape == (MODEL["dimensions"],)


def test_a_changed_model_file_is_refused(tmp_path):
    for name in ("model.onnx", "vocab.txt"):
        (tmp_path / name).write_bytes((FOLDER / name).read_bytes() + b"\n")
    with pytest.raises(ValueError, match=r"model\.onnx is not the expected file"):
        Embedder(tmp_path)
