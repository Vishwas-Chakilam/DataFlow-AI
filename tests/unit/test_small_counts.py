"""What a model reads about a run says nothing exact about fewer rows than the policy's smallest group."""

from __future__ import annotations

import json
import random

import pytest

from luna_abilities import project
from luna_domain.views import (
    ChartSpec,
    ColumnProfile,
    InsightsView,
    MissingnessView,
    ModelView,
    ProfileView,
    SegmentsView,
)

K = 10


class Words:
    def categories(self, values, _dataset, **_):
        return {v: f"value_{i}" for i, v in enumerate(dict.fromkeys(values), 1)}


def test_rows_that_left_cannot_be_worked_out():
    rng = random.Random(3)
    for _ in range(3000):
        parts = {"merged": rng.choice([0, 0, rng.randint(1, 30)]), "held_back": rng.choice([0, 0, rng.randint(1, 30)]), "set_aside": rng.choice([0, 0, rng.randint(1, 30)])}
        gone = sum(parts.values())
        after = rng.randint(0, 200)
        found = project.flow(after + gone, after, parts, K)
        shown = {k: v for k, v in found.items() if k in parts}
        assert not any(0 < v < K for v in found.values() if isinstance(v, int))
        if any(0 < v < K for v in parts.values()):
            assert not shown  # with all but one, the last could be worked out
        if isinstance(found["rows_in"], int) and isinstance(found["rows_out"], int):
            assert not 0 < found["rows_in"] - found["rows_out"] < K
        if not any(0 < v < K for v in (after, gone, *parts.values())):
            assert found == {"rows_in": after + gone, "rows_out": after} | parts


@pytest.mark.parametrize(("part", "whole", "said"), [(0, 100, 0.0), (9, 100, "fewer than 10 rows"), (10, 100, 10.0), (91, 100, "all but fewer than 10 rows"), (90, 100, 90.0), (100, 100, 100.0), (0, 0, 0.0)])
def test_shares(part, whole, said):
    assert project.portion(part, whole, K) == said


def scores(tp: int, fp: int, fn: int, tn: int) -> ModelView:
    n = tp + fp + fn + tn
    every = {"pr_auc": 0.71, "roc_auc": 0.82, "precision": tp / max(tp + fp, 1), "recall": tp / max(tp + fn, 1), "brier": 0.11, "error_cost_per_row": (fp + fn) / n}
    return ModelView(outcome="qualified", outcome_reason="", holdout_rows=n, unresolved_rows=3, holdout_metrics=every, baseline_holdout_metrics=every | {"pr_auc": (tp + fn) / n},
                     confusion={"tp": tp, "fp": fp, "fn": fn, "tn": tn})


def test_right_and_wrong_counts():
    shown = project.model(Words(), scores(40, 12, 11, 60), "d", K)
    assert shown["right_and_wrong_on_test_rows"] == {"correctly_yes": 40, "wrongly_yes": 12, "missed_yes": 11, "correctly_no": 60} and "precision" in shown["test_scores"]
    hidden = project.model(Words(), scores(40, 7, 11, 60), "d", K)
    assert "Not shown" in hidden["right_and_wrong_on_test_rows"] and hidden["rows_not_settled"] == "fewer than 10"
    assert set(hidden["test_scores"]) == {"pr_auc", "roc_auc", "brier"} == set(hidden["simple_guess_scores"])  # precision and size would give the count away
    assert project.model(Words(), scores(4, 7, 2, 60), "d", K)["simple_guess_scores"] == {}


def column(name: str, **counts: int) -> dict:
    return {"column": name, "absent": 0, "unknown": 0, "inapplicable": 0, "invalid": 0, "ambiguous": 0, "total": 200, "denominator": 200, "treatment": ""} | counts


def test_gaps():
    view = MissingnessView(row_count=200, policy_limit=0.2, columns=[
        column("full"), column("few", absent=4), column("many", absent=50), column("mixed", absent=50, invalid=2), column("nearly_all", absent=195),
        column("grouped", absent=40, group_label="region", by_group=[{"group": "North", "missing": 3, "total": 100}, {"group": "South", "missing": 37, "total": 100}, {"group": "Tiny", "missing": 5, "total": 6}])])
    found = project.missingness(Words(), view, "d", K)
    by = {c["column"]: c for c in found["columns_with_gaps"]}
    assert found["columns_without_gaps"] == 1 and "full" not in by
    assert by["few"]["missing_percent"] == "fewer than 10 rows" and "left_empty" not in by["few"]
    assert by["many"]["missing_percent"] == 25.0 and by["many"]["left_empty"] == 50
    assert by["mixed"]["missing_percent"] == 26.0 and "left_empty" not in by["mixed"]  # 52 less 50 would be 2
    assert by["nearly_all"]["missing_percent"] == "all but fewer than 10 rows"
    assert by["grouped"]["by_group"]["groups"] == [{"group": "value_1", "missing_percent": "fewer than 10 rows"}, {"group": "value_2", "missing_percent": 37.0}]


def test_a_column_and_a_decision():
    entry = ColumnProfile(name="amount", position=0, logical_type="number", type_confidence=1, null_count=3, distinct_count=90, invalid_count=2, ambiguous_date_count=1, median=5)
    view = ProfileView(row_count=200, column_count=1, exact_duplicate_rows=4, schema_fingerprint="", sample_policy="", grain="unknown", columns=[entry])
    found = project.profile(Words(), view, "d", K)
    assert found["identical_rows"] == "fewer than 10" and found["repeated_events"] is None  # never counted is not the same as none
    assert found["columns"][0] == {"name": "amount", "type": "number", "missing_percent": "fewer than 10 rows", "different_values": 90, "unreadable_values": "fewer than 10",
                                   "dates_that_can_be_read_two_ways": "fewer than 10", "middle_value": 5}
    facts = {"held_back_rows": 3, "rows": 200, "folds": 4, "limit": 0.2, "missing_fraction": 0.02, "missing_rows": 4}
    assert project._facts(facts, [], 200, K) == {"held_back_rows": "fewer than 10", "rows": 200, "folds": 4, "limit": 0.2, "missing_percent": "fewer than 10 rows", "missing_rows": "fewer than 10"}
    assert project._facts({"null_fraction": 0.31}, [], 200, K) == {"null_percent": 31.0}


def test_a_policy_that_became_stricter_also_covers_older_charts_and_groups():
    axis = {"field": "region", "label": "Region", "type": "nominal"}
    chart = ChartSpec(id="c", kind="bar", title="", question="", x=axis, y=axis | {"field": "records"}, rows=[{"x": "North", "y": 50, "n": 50}, {"x": "South", "y": 7, "n": 7}],
                      denominator=57, denominator_label="records", score=1, source_columns=["region"])
    told = project.insights(Words(), InsightsView(row_count=57, scope="", charts=[chart]), "d", K)
    assert [p["rows"] for p in told["charts"][0]["points"]] == [50]
    groups = SegmentsView(eligible=True, reason="", groups=[{"label": "Group 1", "size": 90, "share": 0.93, "highlights": []}, {"label": "Group 2", "size": 7, "share": 0.07, "highlights": []}])
    assert "7" not in json.dumps(project.segments(Words(), groups, "d", K))
