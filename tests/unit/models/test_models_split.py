import numpy as np
import pytest

from luna_domain.contracts import Policy, PredictionContract, TaskType
from luna_models import prepare
from luna_models.evaluate import bootstrap, chance_score, choose_threshold, metric, subgroup_results

N = 1000
Y = (np.random.default_rng(1).random(N) < 0.3).astype(float)
TIMES = np.sort(np.random.default_rng(2).random(N) * 400)
GROUPS = np.array([f"g:{i}" for i in np.random.default_rng(3).integers(0, 150, N)], dtype=object)


def contract(**extra):
    return PredictionContract(prediction_unit="x", target_column="y", positive_label="1", prediction_time_column="t", feature_columns=["a"], **extra)


def split(kind, times=TIMES, groups=None, y=Y, policy=Policy(), **extra):  # noqa: B008
    c = contract(**extra)
    result = prepare.split_holdout(kind, y, times, groups, c, policy, 0.2, 7)
    prepare.require_support(result, kind, y, c, policy)
    prepare.make_folds(result, kind, y, times, groups, c, 5, 7)
    assert not np.intersect1d(result.train, result.holdout).size
    for a, b in result.folds:
        assert not np.intersect1d(a, b).size
        assert np.isin(np.concatenate([a, b]), result.train).all()
    return result


def test_time_holdout_is_later_and_never_splits_a_day():
    s = split("time")
    assert np.floor(TIMES[s.train]).max() < np.floor(TIMES[s.holdout]).min()
    assert abs(len(s.holdout) / N - 0.2) < 0.02
    assert all(TIMES[a].max() < TIMES[b].min() for a, b in s.folds)


def test_time_split_leaves_a_gap_for_outcomes_to_settle():
    s = split("time", horizon_days=30)
    assert TIMES[s.holdout].min() - TIMES[s.train].max() >= 29
    assert len(s.train) + len(s.holdout) + len(s.gap) == N
    assert all(TIMES[b].min() - TIMES[a].max() >= 29 for a, b in s.folds)


def test_rows_without_a_prediction_time_are_left_out():
    times = TIMES.copy()
    times[::50] = np.nan
    s = split("time", times)
    assert set(s.untimed) == set(range(0, N, 50))
    assert "SPLIT-003" in [d.rule_id for d in s.decisions]


def test_groups_stay_whole():
    s = split("group", groups=GROUPS, group_column="g")
    assert not set(GROUPS[s.train]) & set(GROUPS[s.holdout])
    timed = split("time", groups=GROUPS, group_column="g")
    for whole in (s, timed):
        assert all(not set(GROUPS[a]) & set(GROUPS[b]) for a, b in whole.folds)
    assert all(TIMES[a].max() < TIMES[b].min() for a, b in timed.folds)
    assert any("also appears in training" in item for item in timed.limitations)


def test_time_wins_when_groups_cannot_also_be_kept_apart():
    two = np.array([f"g:{i % 2}" for i in range(N)], dtype=object)
    s = split("time", groups=two, group_column="g", horizon_days=30)
    assert all(TIMES[b].min() - TIMES[a].max() >= 29 for a, b in s.folds)
    assert any("do not show how well entirely new ones" in item for item in s.limitations)


@pytest.mark.parametrize("horizon", [250, 310, 390])
def test_too_little_settled_history_is_ineligible(horizon):
    """Rows whose outcome was not known yet are never used to make up the numbers."""
    with pytest.raises(prepare.Ineligible) as stop:
        split("time", horizon_days=horizon)
    assert stop.value.decision.rule_id == "ELIG-005"
    assert f"{horizon} days for outcomes to become known" in stop.value.decision.reason


def test_policy_minimums_apply_after_the_gap():
    split("time", horizon_days=100, policy=Policy(min_labeled_rows=700))
    with pytest.raises(prepare.Ineligible) as stop:
        split("time", horizon_days=100, policy=Policy(min_labeled_rows=800))
    assert "100 days" in stop.value.decision.reason


def test_random_holdout_keeps_the_outcome_mix():
    s = split("random")
    assert abs(Y[s.train].mean() - Y[s.holdout].mean()) < 0.01


def test_tiny_folds_are_ineligible():
    y = np.zeros(N)
    y[:40] = 1  # every positive is early, so the holdout has none
    with pytest.raises(prepare.Ineligible) as stop:
        split("time", y=y)
    assert stop.value.decision.rule_id == "ELIG-005"


def test_threshold_follows_declared_costs_and_sits_between_scores():
    p = np.array([0.1, 0.2, 0.4, 0.6, 0.9])
    y = np.array([0, 1, 0, 0, 1])
    assert choose_threshold(y, p, contract(cost_false_negative=10)) == pytest.approx(0.15)
    assert choose_threshold(y, p, contract(cost_false_positive=10)) == pytest.approx(0.75)


@pytest.mark.parametrize("task", [TaskType.BINARY, TaskType.REGRESSION])
def test_bootstrap_matches_scoring_the_drawn_rows(task):
    rng = np.random.default_rng(4)
    p = np.round(rng.random(300), 1)  # many ties
    y = (rng.random(300) < p).astype(float) if task is TaskType.BINARY else p * 7 + rng.normal(size=300)
    interval, least_gain = bootstrap(y, p, np.full(300, y.mean()), None, task, 9)
    again = np.random.default_rng(9)
    picks = [again.integers(0, 300, 300) for _ in range(1000)]
    np.testing.assert_allclose(interval, np.percentile([metric(y[i], p[i], task) for i in picks], [2.5, 97.5]))
    assert np.isfinite(least_gain)


def test_chance_score_allows_for_luck_on_small_samples():
    rng = np.random.default_rng(6)
    y = (rng.random(120) < 0.2).astype(float)
    level = chance_score(y, rng.random(120), 1)
    assert level > y.mean() + 0.05
    assert np.mean([metric(y, rng.random(120), TaskType.BINARY) > level for _ in range(400)]) < 0.06


def test_small_subgroups_are_withheld_and_thin_ones_have_no_score():
    region = np.array(["a"] * 500 + ["b"] * 491 + ["c"] * 9, dtype=object)
    y = Y.copy()
    y[500:] = 0
    results, withheld = subgroup_results({"region": region}, {"region": ["a", "b", "c"]}, y, Y * 0.5, TaskType.BINARY, 10)
    assert withheld == 1
    assert [(r.group, r.metric is None) for r in results] == [("a", False), ("b", True)]
    assert "Insufficient evidence" in results[1].note
