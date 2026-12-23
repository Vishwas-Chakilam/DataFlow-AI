"""Finished runs with planted private values, for the memory tests. Synthetic data only."""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import UTC, datetime

from luna_domain.contracts import DataContract, PredictionContract
from luna_domain.memory import RunFacts
from luna_domain.receipts import Decision, Receipt, RowCounts, StageStatus
from luna_domain.views import ColumnProfile, ModelView, ProfileView, ValueCount

CANARY = "ZEBRA-7731-PRIVATE"
NOW = datetime(2026, 1, 5, tzinfo=UTC)
COLUMNS = [
    ("invoice_id", "identifier"), ("updated_at", "datetime"), ("issue_date", "date"), ("due_date", "date"), ("amount", "number"),
    ("region", "category"), ("days_late", "integer"), ("closed_date", "date"), ("paid_late", "category"), ("contact_email", "text"),
]
PREDICTION = PredictionContract(
    prediction_unit=f"one invoice {CANARY}", target_column="paid_late", positive_label=f"yes {CANARY}", negative_labels=[f"no {CANARY}"],
    prediction_time_column="issue_date", feature_columns=["amount", "region", "due_date"])


def fingerprint(columns=COLUMNS) -> str:
    return hashlib.sha256(json.dumps([list(c) for c in columns], separators=(",", ":")).encode()).hexdigest()


def profile(columns=COLUMNS) -> ProfileView:
    return ProfileView(
        row_count=2000, column_count=len(columns), exact_duplicate_rows=3, schema_fingerprint=fingerprint(columns), sample_policy=f"All {CANARY}",
        grain="declared", time_column="issue_date", time_start="2025-01-01", time_end="2025-06-30",
        columns=[ColumnProfile(name=n, position=i, logical_type=t, type_confidence=1, null_count=0, distinct_count=9, minimum=CANARY, maximum=CANARY,
                               top_values=[ValueCount(value=CANARY, count=4)], note=CANARY) for i, (n, t) in enumerate(columns)])


def decision(rule: str, subject: str, outcome: str = "flagged", **facts) -> Decision:
    return Decision(rule_id=rule, subject=subject, outcome=outcome, reason=f"Because of {CANARY}", facts={"example": CANARY, **facts})


def receipt(kind: str, *decisions: Decision, rows: int = 2000) -> Receipt:
    return Receipt(node_id=f"{kind}-zebra-7731", node_kind=kind, status=StageStatus.PASS, recipe_version=f"{kind}/1", warnings=[CANARY],
                   rows=RowCounts(input=rows, output=rows), decisions=list(decisions), started_at=NOW, finished_at=NOW)


def finished(columns=COLUMNS, **changes) -> RunFacts:
    values = {
        "profile": profile(columns), "data_contract": DataContract(event_id_column="invoice_id", order_column="updated_at",
                                                                   date_order={"due_date": "day_first"}, units={"amount": CANARY}),
        "prediction_contract": PREDICTION, "stages": ["inspect", "profile", "standardize", "deduplicate", "missing", "train", "publish"],
        "plan_decisions": [decision("PLAN-060", "run"), decision("PLAN-020", "run"), decision("PLAN-060", "run")],
        "receipts": [
            receipt("standardize", decision("STD-008", "due_date", ambiguous_rows=200, rows=2000), decision("STD-010", "due_date")),
            receipt("deduplicate", decision("DUP-002", "invoice_id", "review", held_back_rows=20)),
            receipt("missing", decision("MISS-001", "region", "review", missing_fraction=0.4531)),
        ],
        "model": ModelView(
            outcome="qualified", outcome_reason=CANARY, target="paid_late", positive_label=CANARY, prediction_unit=CANARY, metric="PR-AUC",
            holdout_metrics={"pr_auc": 0.61234}, baseline_holdout_metrics={"pr_auc": 0.35},
            features_excluded=[decision("LEAK-001", "contact_email"), decision("LEAK-002", "days_late"), decision("LEAK-003", "closed_date")]),
        "reviews": [("missing", "approved")],
    }
    return RunFacts(**(values | changes))


class HashedEmbedder:
    """TEST ONLY. Deterministic word hashing in place of the real model; it knows no synonyms and must never ship."""

    model = "test/hashed-words"

    def __call__(self, texts: list[str]) -> list[list[float]]:
        return [self._one(t) for t in texts]

    @staticmethod
    def _one(text: str) -> list[float]:
        vector = [0.0] * 384
        for word in re.findall(r"\w+", text.lower()):
            vector[int(hashlib.sha256(word.encode()).hexdigest()[:8], 16) % 384] += 1
        size = math.sqrt(sum(v * v for v in vector)) or 1
        return [v / size for v in vector]


def stored_profile(monkeypatch, org, run) -> str:
    """Give a run a finished profile in a pretended file storage, and return a label that is in it."""
    import uuid
    from types import SimpleNamespace

    from luna_platform.db import tx

    profile, op = finished().profile, uuid.uuid4().hex
    with tx() as conn:
        conn.execute("INSERT INTO manifests (op_key, tenant_id, run_id, node_id, status, attempt_token) VALUES (%s, %s, %s, 'profile', 'committed', %s)", (op, org.id, run, uuid.uuid4()))
        conn.execute("INSERT INTO artifacts (tenant_id, run_id, node_id, op_key, name, kind, media_type, sensitivity, retention_class, storage_key, sha256, bytes)"
                     " VALUES (%s, %s, 'profile', %s, 'profile.json', 'profile', 'application/json', 'aggregate', 'run', %s, 'x', 1)", (org.id, run, op, op))
    monkeypatch.setattr("luna_platform.storage.storage", lambda: SimpleNamespace(read=lambda _key: profile.model_dump_json().encode()))
    return next(v.value for c in profile.columns for v in c.top_values)
