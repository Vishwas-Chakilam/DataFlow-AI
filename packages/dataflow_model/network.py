"""Neural networks as plain arrays. They were trained with PyTorch, which is not needed to use them."""

from __future__ import annotations

import numpy as np

Array = np.ndarray
CHUNK = 20_000  # a large file does not need all its rows in memory twice


class Network:
    """Connected layers. `head` is "classes" (a probability per answer), "value" (one number) or
    "rebuild" (how badly the record is reproduced: high means unusual)."""

    def __init__(self, layers: list[tuple[Array, Array]], head: str):
        self.layers, self.head = layers, head

    def _forward(self, x: Array) -> Array:
        for i, (weight, bias) in enumerate(self.layers):
            x = x @ weight + bias
            if i < len(self.layers) - 1:
                x = np.maximum(x, 0)
        return x

    def _answer(self, x: Array) -> Array:
        out = self._forward(x)
        if self.head == "classes":
            e = np.exp(out - out.max(axis=1, keepdims=True))
            return e / e.sum(axis=1, keepdims=True)
        return ((out - x) ** 2).mean(axis=1) if self.head == "rebuild" else out[:, 0]

    def _run(self, x: Array) -> Array:
        x = np.asarray(x, dtype=np.float32)
        return np.concatenate([self._answer(x[i : i + CHUNK]) for i in range(0, max(len(x), 1), CHUNK)])

    def predict_proba(self, x: Array) -> Array:
        return self._run(x)

    def predict(self, x: Array) -> Array:
        out = self._run(x)
        return out.argmax(axis=1) if self.head == "classes" else out


class Recurrent:
    """A gated recurrent unit over a window of past periods, then one dense layer: the next value."""

    def __init__(self, gates: tuple[Array, Array, Array, Array], dense: tuple[Array, Array], steps: int, channels: int):
        self.gates, self.dense, self.steps, self.channels = gates, dense, steps, channels

    def predict(self, x: Array) -> Array:
        inner, inner_bias, again, again_bias = self.gates  # rows ordered reset, update, new
        size = inner.shape[0] // 3
        x = np.asarray(x, dtype=np.float32)
        window = x[:, : self.steps * self.channels].reshape(len(x), self.steps, self.channels)
        state = np.zeros((len(x), size), dtype=np.float32)
        for t in range(self.steps):
            a, b = window[:, t] @ inner.T + inner_bias, state @ again.T + again_bias
            reset = 1 / (1 + np.exp(-(a[:, :size] + b[:, :size])))
            update = 1 / (1 + np.exp(-(a[:, size : 2 * size] + b[:, size : 2 * size])))
            new = np.tanh(a[:, 2 * size :] + reset * b[:, 2 * size :])
            state = (1 - update) * new + update * state
        weight, bias = self.dense
        return (np.concatenate([state, x[:, self.steps * self.channels :]], axis=1) @ weight + bias)[:, 0]


class PreparedNetwork:
    """A fitted scikit-learn preparation step followed by a network."""

    def __init__(self, prepare: object, network: Network):
        self.steps = [("prepare", prepare), ("model", network)]

    def predict(self, table: object) -> Array:
        return self.steps[1][1].predict(self.steps[0][1].transform(table))

    def predict_proba(self, table: object) -> Array:
        return self.steps[1][1].predict_proba(self.steps[0][1].transform(table))
