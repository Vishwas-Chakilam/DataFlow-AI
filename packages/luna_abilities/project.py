"""Rebuilds result views for a model from an allow list.

Views written for people hold cell values in places that look aggregate: common values, group names,
smallest and largest values, chart titles, free sentences. Nothing is copied here because it looked
safe; every field that goes out is named. Categories leave as stand-ins.

People may see that three rows were held back. A model may not: a count or share that rests on fewer rows
than the policy's smallest group leaves as words, and so does any figure it could be worked out from in
the same result.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

from luna_agent.rules import RULES as PLANNING
from luna_analysis.rules import RULES as ANALYSIS
from luna_domain.graph import REGISTRY
from luna_domain.receipts import NodeState, RowCounts
from luna_domain.views import (
    CleaningView,
    ComparisonView,
    InsightsView,
    MissingnessView,
    ModelView,
    ProfileView,
    SegmentsView,
    SummaryView,
)
from luna_models.rules import RULES as MODELS

from .registry import Context

RULES = PLANNING | ANALYSIS | MODELS
MAX_COLUMNS = 60
STATES = {str(s) for s in NodeState}


def share(part: int | float, whole: int | float) -> float:
    """Percent, to one decimal."""
    return round(100 * part / whole, 1) if whole else 0.0


def small(count: int, smallest: int) -> bool:
    return 0 < count < smallest


def few(count: int | None, smallest: int) -> int | str | None:
    """A number of rows, or that there were only a few. None stays: it was not counted."""
    return f"fewer than {smallest}" if count is not None and small(count, smallest) else count


def portion(part: int, whole: int, smallest: int) -> float | str:
    """Percent, unless the part or what is left of the whole is only a few rows."""
    if small(part, smallest):
        return f"fewer than {smallest} rows"
    return f"all but fewer than {smallest} rows" if small(whole - part, smallest) else share(part, whole)


def flow(before: int, after: int, parts: dict[str, int], smallest: int) -> dict[str, Any]:
    """Rows in, rows out and where the others went. Only as much as does not give a small part away by subtraction."""
    if small(after, smallest) or small(before - after, smallest):
        return {"rows_in": few(before, smallest), "rows_out": few(after, smallest) if small(after, smallest) else f"all but fewer than {smallest}"}
    detail: dict[str, Any] = {"rows_left_out": before - after} if any(small(n, smallest) for n in parts.values()) else parts
    return {"rows_in": before, "rows_out": after} | detail


def summary(view: SummaryView, smallest: int) -> dict[str, Any]:
    return flow(view.source_rows, view.analyzed_rows, {"repeats_merged": view.merged_rows, "conflicting_rows_held_back": view.quarantined_rows,
                                                       "malformed_rows_set_aside": view.rejected_rows}, smallest) | {"model": view.model_outcome}


def profile(context: Context, view: ProfileView, dataset: str, smallest: int) -> dict[str, Any]:
    columns = []
    for c in view.columns[:MAX_COLUMNS]:
        private = c.sensitivity != "none" or c.logical_type in ("identifier", "text")
        entry: dict[str, Any] = {"name": c.name, "type": c.logical_type, "missing_percent": portion(c.null_count, view.row_count, smallest), "different_values": c.distinct_count}
        if c.invalid_count:
            entry["unreadable_values"] = few(c.invalid_count, smallest)
        if c.ambiguous_date_count:
            entry["dates_that_can_be_read_two_ways"] = few(c.ambiguous_date_count, smallest)
        if private:
            entry["private"] = True
        elif c.logical_type in ("category", "boolean"):
            common = [t for t in c.top_values if t.count >= smallest]
            names = context.categories([t.value for t in common], dataset, private=False)
            entry["common_values"] = [{"value": names[t.value], "rows": t.count} for t in common]
        elif c.median is not None and c.logical_type in ("number", "integer") and view.row_count - c.null_count >= smallest:
            entry["middle_value"] = c.median
        columns.append(entry)
    return {"rows": few(view.row_count, smallest), "identical_rows": few(view.exact_duplicate_rows, smallest), "repeated_events": few(view.duplicate_event_rows, smallest),
            "conflicting_events": few(view.conflicting_event_rows, smallest), "columns": columns, "more_columns": max(0, len(view.columns) - MAX_COLUMNS)}


def _rows(counts: RowCounts, smallest: int) -> dict[str, Any]:
    return flow(counts.input, counts.output, {"merged": counts.merged, "held_back": counts.quarantined, "set_aside": counts.rejected}, smallest)


def cleaning(views: list[CleaningView], smallest: int) -> list[dict[str, Any]]:
    return [{"stage": REGISTRY[v.stage].title} | _rows(v.rows, smallest) | {
             "changes": [{"rule": r.rule_id, "meaning": RULES.get(r.rule_id, ""), "column": r.column, "values_changed": few(r.affected, smallest), "of": r.denominator} for r in v.rules[:40]],
             "totals": [{"column": t.column, "unit": t.unit, "all_rows": t.source, "analyzed": t.analyzed} for t in v.totals[:20]]} for v in views]


def missingness(context: Context, view: MissingnessView, dataset: str, smallest: int) -> dict[str, Any]:
    counted = gaps(view)
    columns = sorted((c for c in view.columns if counted[c.column][0]), key=lambda c: -counted[c.column][0])
    found = []
    for c in columns[:30]:
        entry: dict[str, Any] = {"column": c.column, "missing_percent": portion(*counted[c.column], smallest), "over_the_limit": c.exceeds_policy}
        kinds = {"left_empty": c.absent, "marked_unknown": c.unknown, "unreadable": c.invalid, "date_can_be_read_two_ways": c.ambiguous}
        if not any(small(n, smallest) for n in kinds.values()):
            entry |= kinds
        if c.inapplicable and not small(c.inapplicable, smallest):
            entry["does_not_apply"] = c.inapplicable
        groups = [g for g in c.by_group if g.total >= smallest]
        if groups and c.group_label:
            names = context.categories([g.group for g in groups], dataset)
            entry["by_group"] = {"split_by": c.group_label, "groups": [{"group": names[g.group], "missing_percent": portion(g.missing, g.total, smallest)} for g in groups]}
        found.append(entry)
    return {"rows": few(view.row_count, smallest), "limit_percent": round(100 * view.policy_limit, 1), "columns_with_gaps": found, "columns_without_gaps": len(view.columns) - len(columns)}


def gaps(view: MissingnessView | None) -> dict[str, tuple[int, int]]:
    """For each column, how many values are missing and how many there should be."""
    return {c.column: (c.absent + c.unknown + c.invalid + c.ambiguous, c.denominator) for c in view.columns} if view else {}


def insights(context: Context, view: InsightsView, dataset: str, smallest: int) -> dict[str, Any]:
    charts = []
    for c in view.charts:
        rows = [r for r in c.rows if r.n >= smallest][:40]  # the policy may be stricter now than when the chart was made
        grouped = c.x.type == "nominal" and c.x.field != "field"  # “field” means the bars are column names
        names = context.categories([r.x for r in rows], dataset, private=False) if grouped else {}
        points = []
        for r in rows:
            point: dict[str, Any] = {"x": names.get(r.x, r.x), "y": r.y, "rows": r.n}
            if c.x.field == "field" and r.series:
                point["with"] = r.series
            points.append(point)
        charts.append({"asks": c.question, "x": c.x.label, "y": c.y.label, "unit": c.y.unit, "points": points, "based_on_rows": c.denominator, "groups_hidden": c.suppressed_groups})
    return {"rows": view.row_count, "charts": charts, "note": "These are associations in this data. They do not show cause."}


def segments(context: Context, view: SegmentsView, dataset: str, smallest: int) -> dict[str, Any]:
    if any(g.size < smallest for g in view.groups):
        return {"groups_found": view.eligible, "note": f"A group has fewer than {smallest} rows, so the groups are not shown."}
    names = context.categories([g.label for g in view.groups], dataset)
    return {"groups_found": view.eligible, "steadiness": view.stability, "columns_used": view.fields,
            "groups": [{"group": names[g.label], "rows": g.size, "percent": round(100 * g.share, 1)} for g in view.groups]}


# Scores that do not say how many rows were right or wrong in one way
WHOLE_SCORES = {"pr_auc", "roc_auc", "brier", "mae", "rmse"}


def model(context: Context, view: ModelView, dataset: str, smallest: int) -> dict[str, Any]:
    subgroups = [s for s in view.subgroups if s.n >= smallest][:30]
    names = context.categories([s.group for s in subgroups], dataset)
    cells, tests, guesses = view.confusion, view.holdout_metrics, view.baseline_holdout_metrics
    hidden = cells is not None and any(small(n, smallest) for n in cells.values())
    if hidden:
        tests, guesses = ({k: v for k, v in scores.items() if k in WHOLE_SCORES} for scores in (tests, guesses))
    if cells and min(cells["tp"] + cells["fn"], cells["fp"] + cells["tn"]) < smallest:
        guesses = {}  # a simple guess scores exactly the share of the rarer outcome
    return {
        "result": view.outcome, "kind": view.task, "predicts": view.target, "score_name": view.metric, "better_is": view.metric_direction, "rows_learned_from": view.train_rows,
        "rows_tested_on": view.holdout_rows, "rows_not_settled": few(view.unresolved_rows, smallest), "needed_gain_over_simple_guess": view.promotion_margin,
        "candidates": [{"name": c.name, "status": c.status, "average_score": c.mean, "spread": c.std} for c in view.candidates],
        "models": [{"name": m.name, "result": m.status, "recommended": m.recommended, "score": m.score, "simple_guess_score": m.baseline_score if guesses else None,
                    "uses_most": [{"column": d.column, "share": d.share} for d in m.drivers[:5]]} for m in view.models],
        "test_scores": tests, "simple_guess_scores": guesses, "likely_range": view.holdout_interval,
        "right_and_wrong_on_test_rows": f"Not shown, because one kind has fewer than {smallest} rows. The person can see it in the results." if hidden
        else {"correctly_yes": cells["tp"], "wrongly_yes": cells["fp"], "missed_yes": cells["fn"], "correctly_no": cells["tn"]} if cells else None,
        "columns_used": view.features_used, "columns_left_out": [{"column": d.subject, "why": RULES.get(d.rule_id, "")} for d in view.features_excluded[:40]],
        "by_group": [{"split_by": s.column, "group": names[s.group], "rows": s.n, "score": s.metric} for s in subgroups],
    }


def comparison(view: ComparisonView, before: MissingnessView | None, after: MissingnessView | None, smallest: int) -> dict[str, Any]:
    sides = [{c.key: getattr(c, side) for c in view.counts} for side in ("before", "after")]
    first, second = gaps(before), gaps(after)
    return {
        "possible": view.available, "columns_added": view.columns_added, "columns_removed": view.columns_removed,
        "columns_with_a_new_type": [{"column": c.column, "before": c.before, "after": c.after} for c in view.columns_retyped],
        "maybe_renamed": [{"before": r.before, "after": r.after} for r in view.possible_renames],
        "rows": dict(zip(("before", "after"), [flow(s["source_rows"], s["analyzed_rows"], {"repeats_merged": s["merged_rows"], "conflicting_rows_held_back": s["quarantined_rows"],
                                                                                           "malformed_rows_set_aside": s["rejected_rows"]}, smallest) for s in sides if s], strict=False)),
        "totals": [{"column": t.column, "unit": t.unit, "before": t.before, "after": t.after} for t in view.totals[:30]],
        "gaps_percent": [{"column": g.column, "before": portion(*first[g.column], smallest), "after": portion(*second[g.column], smallest)}
                         for g in view.gaps[:30] if g.column in first and g.column in second],
        "model_score": {"name": view.model.metric, "before": view.model.score_before, "after": view.model.score_after} if view.model else None,
    }


def _facts(facts: dict[str, Any], columns: Collection[str], rows: int, smallest: int) -> dict[str, Any]:
    """Numbers, and names of columns that exist. Any other text could be a value from the file."""
    kept: dict[str, Any] = {}
    for key, value in facts.items():
        if isinstance(value, int) and not isinstance(value, bool) and (key.endswith("rows") or key == "events"):
            kept[key] = few(value, smallest)
        elif key in ("missing_fraction", "null_fraction") and isinstance(value, int | float):
            of = facts.get("rows") or rows
            kept[key.replace("fraction", "percent")] = portion(round(value * of), of, smallest)
        elif isinstance(value, bool | int | float):
            kept[key] = value
        elif isinstance(value, list) and value and all(v in columns for v in value if isinstance(v, str)) and all(isinstance(v, str) for v in value):
            kept[key] = value[:40]
        elif isinstance(value, str) and value in columns:
            kept[key] = value
    return kept


def plan(run: dict[str, Any], columns: Collection[str], smallest: int, about: str | None = None) -> dict[str, Any]:
    """The stages of a run, what each decided and the written rule behind it."""
    nodes = {n["node_id"]: n for n in run["nodes"]}
    known = {*columns, *nodes, "run", "cleaned dataset"}
    counts = {n["node_id"]: RowCounts.model_validate(n["receipt"]["rows"]) for n in run["nodes"] if (n["receipt"] or {}).get("rows")}
    rows = max((c.input for c in counts.values()), default=0)
    decisions = []
    receipts = [(n["node_id"], d) for n in run["nodes"] if n["receipt"] for d in n["receipt"].get("decisions", [])]
    for stage, d in [*((None, d) for d in run["plan"]["decisions"]), *receipts]:
        decisions.append({"stage": stage, "about": d["subject"] if d["subject"] in known else None, "rule": d["rule_id"], "meaning": RULES.get(d["rule_id"], ""), "facts": _facts(d.get("facts", {}), columns, rows, smallest)})
    stages = [{"stage": n["node_id"], "does": REGISTRY[n["kind"]].purpose, "title": REGISTRY[n["kind"]].title, "state": n["state"] if n["state"] in STATES else None,
               "settings": {k: v for k, v in _settings(run, n["node_id"]).items() if isinstance(v, bool | int | float) or v in columns or k in ("survivor", "on_conflict", "on_exceed", "split", "candidates")},
               "rows": _rows(counts[n["node_id"]], smallest) if n["node_id"] in counts else None} for n in run["nodes"]]
    if about:
        text = about.strip().casefold()
        stages = [s for s in stages if text in (s["stage"].casefold(), s["title"].casefold())]
        decisions = [d for d in decisions if text in (str(d["about"]).casefold(), d["rule"].casefold(), str(d["stage"]).casefold()) or any(text == s["stage"] == d["about"] for s in stages)]
    planner = run["plan"]["planner"]
    return {"status": run["status"], "planned_by": "built-in rules" if not planner or planner.startswith("luna-rules") else "language model", "stages": stages, "decisions": decisions[:60],
            "waiting_for_a_person": [r["node_id"] for r in run["reviews"] if r["status"] == "open"]}


def _settings(run: dict[str, Any], node_id: str) -> dict[str, Any]:
    return next((n["params"] for n in run["plan"]["graph"]["nodes"] if n["id"] == node_id), {})
