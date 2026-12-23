"""Deep learning with PyTorch. Used only while training: the finished network is handed over as plain arrays."""

from __future__ import annotations

import copy
from typing import Any

import numpy as np

from dataflow_model.network import Network, Recurrent

from .winlibs import prepare

prepare()

import torch  # noqa: E402
from torch import nn  # noqa: E402

BATCH = 256
PATIENCE = 10


def _steady(seed: int) -> None:
    """Same data and seed, same network."""
    torch.manual_seed(seed)
    torch.set_num_threads(1)
    torch.use_deterministic_algorithms(True)


def _train(model: nn.Module, x: torch.Tensor, target: torch.Tensor, loss: Any, seed: int, epochs: int, check: np.ndarray) -> None:
    """Stops when rows set aside from the training rows stop improving, and keeps the best state."""
    order = torch.Generator().manual_seed(seed)
    held = torch.from_numpy(check)
    learn_x, learn_y, check_x, check_y = x[~held], target[~held], x[held], target[held]
    optimizer = torch.optim.AdamW(model.parameters(), lr=2e-3, weight_decay=1e-2)
    best, best_state, waited = float("inf"), copy.deepcopy(model.state_dict()), 0
    for _ in range(epochs):
        model.train()
        for part in torch.randperm(len(learn_x), generator=order).split(BATCH):
            if len(part) < 2:
                continue
            optimizer.zero_grad()
            loss(model(learn_x[part]), learn_y[part]).backward()
            nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            optimizer.step()
        model.eval()
        with torch.no_grad():
            now = float(loss(model(check_x), check_y))
        if now < best - 1e-5:
            best, best_state, waited = now, copy.deepcopy(model.state_dict()), 0
        else:
            waited += 1
            if waited >= PATIENCE:
                break
    model.load_state_dict(best_state)
    model.eval()


def _array(tensor: torch.Tensor) -> np.ndarray:
    return tensor.detach().numpy().astype(np.float32).copy()


class _Embedded(nn.Module):
    """One small learned vector per category value, then dense layers."""

    def __init__(self, numbers: int, sizes: list[int], outputs: int, hidden: list[int], dropout: float):
        super().__init__()
        self.numbers, self.sizes = numbers, sizes
        self.tables = nn.ParameterList(nn.Parameter(torch.randn(s, min(16, (s + 3) // 2)) * 0.1) for s in sizes)
        width = numbers + sum(t.shape[1] for t in self.tables)
        layers: list[nn.Module] = []
        for size in hidden:
            layers += [nn.Linear(width, size), nn.ReLU(), nn.Dropout(dropout)]
            width = size
        self.body = nn.Sequential(*layers, nn.Linear(width, outputs))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        parts, at = [x[:, : self.numbers]], self.numbers
        for table in self.tables:  # each block is a one-hot row, so this looks up the category's vector
            parts.append(x[:, at : at + len(table)] @ table)
            at += len(table)
        return self.body(torch.cat(parts, dim=1))

    def layers(self) -> list[tuple[np.ndarray, np.ndarray]]:
        """The category vectors are folded into the first layer, which gives the same answers with less to ship."""
        dense = [(_array(m.weight).T, _array(m.bias)) for m in self.body if isinstance(m, nn.Linear)]
        inputs = self.numbers + sum(self.sizes)
        start = np.zeros((inputs, dense[0][0].shape[0]), dtype=np.float32)
        start[range(self.numbers), range(self.numbers)] = 1
        row = column = self.numbers
        for table in self.tables:
            values = _array(table)
            start[row : row + values.shape[0], column : column + values.shape[1]] = values
            row, column = row + values.shape[0], column + values.shape[1]
        return [(start @ dense[0][0], dense[0][1]), *dense[1:]]


class NetworkTrainer:
    """Answers, a number, or (for unusual records) the record itself squeezed through a narrow middle."""

    def __init__(self, head: str, seed: int):
        self.head, self.seed = head, seed
        self.trained: Network | None = None

    def fit(self, prepared: np.ndarray, target: np.ndarray, sizes: list[int]) -> None:
        _steady(self.seed)
        x = torch.from_numpy(np.asarray(prepared, dtype=np.float32))
        rows, width = x.shape
        check = np.random.default_rng(self.seed).permutation(rows) < max(rows * 15 // 100, 1)
        epochs = int(np.clip(400_000 // rows, 20, 120))
        loss: Any
        if self.head == "rebuild":
            narrow = max(2, min(width // 3, 16))
            model = _Embedded(width, [], width, [max(narrow * 3, 8), narrow, max(narrow * 3, 8)], 0.0)
            y, loss = x, nn.MSELoss()
        elif self.head == "classes":
            model = _Embedded(width - sum(sizes), sizes, int(target.max()) + 1, [64, 32], 0.1)
            y, loss = torch.from_numpy(target.astype(np.int64)), nn.CrossEntropyLoss()
        else:
            model = _Embedded(width - sum(sizes), sizes, 1, [64, 32], 0.1)
            # Judged by its typical distance from the truth, so a few huge values do not dominate.
            y, loss = torch.from_numpy(target.astype(np.float32))[:, None], nn.SmoothL1Loss(beta=0.5)
        _train(model, x, y, loss, self.seed, epochs, check)
        self.trained = Network(model.layers(), self.head)


class _Gru(nn.Module):
    def __init__(self, steps: int, channels: int, extra: int, size: int):
        super().__init__()
        self.steps, self.channels = steps, channels
        self.memory = nn.GRU(channels, size, batch_first=True)
        self.dense = nn.Linear(size + extra, 1)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        flat = self.steps * self.channels
        _, last = self.memory(x[:, :flat].reshape(len(x), self.steps, self.channels))
        return self.dense(torch.cat([last[0], x[:, flat:]], dim=1))[:, 0]


def train_recurrent(x: np.ndarray, target: np.ndarray, steps: int, channels: int, seed: int) -> Recurrent:
    """Learns the next value of a series from the window before it. The latest windows decide when to stop."""
    _steady(seed)
    model = _Gru(steps, channels, x.shape[1] - steps * channels, 24)
    check = np.zeros(len(x), dtype=bool)
    check[-max(len(x) * 15 // 100, 1) :] = True
    _train(model, torch.from_numpy(x.astype(np.float32)), torch.from_numpy(target.astype(np.float32)), nn.SmoothL1Loss(beta=0.5), seed, 150, check)
    m = model.memory
    gates = (_array(m.weight_ih_l0), _array(m.bias_ih_l0), _array(m.weight_hh_l0), _array(m.bias_hh_l0))
    return Recurrent(gates, (_array(model.dense.weight).T, _array(model.dense.bias)), steps, channels)
