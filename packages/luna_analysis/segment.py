"""Look for groups of similar rows, and say so plainly when there are none worth showing."""

from __future__ import annotations

import numpy as np
import polars as pl
from sklearn.cluster import KMeans
from sklearn.metrics import adjusted_rand_score, silhouette_score
from sklearn.preprocessing import StandardScaler

from luna_domain.jobs import JobContext
from luna_domain.receipts import ArtifactKind, Check, Decision, JobResult, StageStatus
from luna_domain.views import SegmentGroup, SegmentsView

from .common import NUMERIC, Table, conserved, job, plural, post_outcome, write_json
from .measure import show

SEED = 20260101
MIN_ROWS, MIN_COLUMNS, MAX_COLUMNS = 100, 2, 12
MAX_COLUMN_GAPS, MIN_COMPLETE = 0.3, 0.6
FIT_ROWS, SILHOUETTE_ROWS = 20_000, 2_000
RESAMPLES, MIN_STABILITY, MIN_SEPARATION = 10, 0.6, 0.2


def _columns(table: Table) -> tuple[dict[str, pl.Series], list[str]]:
    """(usable numeric columns, columns left out)."""
    contract = table.ctx.prediction_contract
    blocked = {contract.target_column, *post_outcome(table)} if contract else set()
    usable, left_out = {}, []
    for column in table.columns:
        if column in blocked or table.type(column) not in NUMERIC or table.is_private(column):
            left_out.append(column)
            continue
        values = table.typed(column).cast(pl.Float64)
        if values.null_count() > MAX_COLUMN_GAPS * table.height or values.drop_nulls().n_unique() < 3:
            left_out.append(column)
        else:
            usable[column] = values
    fullest = sorted(usable, key=lambda c: (usable[c].null_count(), table.columns.index(c)))[:MAX_COLUMNS]
    left_out += [c for c in usable if c not in fullest]
    return {c: usable[c] for c in table.columns if c in fullest}, left_out


def _kmeans(k: int, seed: int) -> KMeans:
    return KMeans(n_clusters=k, n_init=5, random_state=seed)


def _stability(points: np.ndarray, labels: np.ndarray, k: int) -> float:
    """Mean adjusted Rand index between the chosen groups and groups found in 80% resamples."""
    rng = np.random.default_rng(SEED)
    scores = []
    for turn in range(RESAMPLES):
        part = rng.choice(len(points), size=int(0.8 * len(points)), replace=False)
        scores.append(adjusted_rand_score(labels, _kmeans(k, SEED + turn + 1).fit(points[part]).predict(points)))
    return float(np.mean(scores))


def _highlights(ctx: JobContext, frame: pl.DataFrame, member: np.ndarray, scaled: np.ndarray) -> list[str]:
    away = scaled[member].mean(axis=0)
    notes = []
    for index in np.argsort(-np.abs(away), kind="stable")[:3]:
        if abs(away[index]) < 0.3:
            continue
        column = frame.columns[index]
        unit = ctx.data_contract.units.get(column)
        here, overall = float(frame[column].filter(pl.Series(member)).median()), float(frame[column].median())
        if show(here) == show(overall):
            continue
        notes.append(f"{column} is {'higher' if here > overall else 'lower'} than usual: "
                     f"typically {show(here)}{f' {unit}' if unit else ''}, against {show(overall)} overall")
    return notes or ["Close to the overall average"]


@job
def run(ctx: JobContext) -> JobResult:
    table = Table(ctx)
    smallest = max(ctx.params["min_group_size"], ctx.policy.min_group_size)
    ctx.progress(0.05, "choosing_columns")
    columns, left_out = _columns(table)
    frame = pl.DataFrame(columns).drop_nulls() if columns else pl.DataFrame()
    names = list(columns)

    def withheld(rule: str, reason: str, stability: float | None = None, **facts) -> JobResult:
        view = SegmentsView(eligible=False, reason=reason, row_count=frame.height, stability=stability, fields=names)
        return _result(ctx, table, view, left_out, Decision(rule_id=rule, subject=ctx.node_id, outcome="withheld", reason=reason, facts=facts))

    if len(names) < MIN_COLUMNS:
        return withheld("SEG-001", f"Finding groups needs at least {MIN_COLUMNS} numeric columns with varied values and few gaps. This table has {len(names)}.",
                        usable_columns=len(names))
    needed = max(MIN_ROWS, 4 * smallest)
    if table.height < needed:
        return withheld("SEG-001", f"Finding groups needs at least {needed:,} rows. This table has {table.height:,}.", rows=table.height)
    if frame.height < max(needed, MIN_COMPLETE * table.height):
        return withheld("SEG-001", f"Too many gaps: only {frame.height:,} of {plural(table.height, 'row')} have a value in every numeric column used.",
                        complete_rows=frame.height, rows=table.height)

    values = frame.to_numpy()
    low, high = np.quantile(values, [0.01, 0.99], axis=0)
    varied = high > low
    if varied.sum() < MIN_COLUMNS:
        return withheld("SEG-001", "The numeric columns barely vary, so there are no groups to find.", usable_columns=int(varied.sum()))
    names = [n for n, keep in zip(names, varied, strict=True) if keep]
    frame, values = frame.select(names), values[:, varied]
    # extreme values would otherwise form tiny groups of their own
    scaled = StandardScaler().fit_transform(np.clip(values, low[varied], high[varied]))
    rng = np.random.default_rng(SEED)
    points = scaled if len(scaled) <= FIT_ROWS else scaled[rng.choice(len(scaled), FIT_ROWS, replace=False)]

    ctx.progress(0.2, "comparing_group_counts")
    best: tuple[float, int, KMeans] | None = None
    distinct = len(np.unique(points, axis=0))
    for k in range(2, min(ctx.params["max_clusters"], distinct - 1) + 1):
        model = _kmeans(k, SEED).fit(points)
        sizes = np.bincount(model.predict(scaled), minlength=k)
        if sizes.min() < smallest:
            continue
        score = float(silhouette_score(points, model.labels_, sample_size=min(SILHOUETTE_ROWS, len(points)), random_state=SEED))
        if best is None or score > best[0]:
            best = (score, k, model)
        ctx.progress(0.2 + 0.4 * k / ctx.params["max_clusters"], "comparing_group_counts")
    if best is None:
        return withheld("SEG-001", f"Every split produced a group with fewer than {smallest} rows.", rows=frame.height)
    separation, k, model = best
    ctx.progress(0.65, "testing_stability")
    stability = _stability(points, model.labels_, k)
    facts = {"groups": k, "stability": round(stability, 3), "separation": round(separation, 3), "rows": frame.height}
    if stability < MIN_STABILITY:
        return withheld("SEG-002", "The groups changed too much when the search was repeated on different samples, so they are not shown.",
                        round(stability, 4), **facts)
    if separation < MIN_SEPARATION:
        return withheld("SEG-004", "The rows do not fall into clearly separate groups.", round(stability, 4), **facts)

    labels = model.predict(scaled)
    order = sorted(range(k), key=lambda g: (-int((labels == g).sum()), g))
    groups = [
        SegmentGroup(label=f"Group {position}", size=int((labels == g).sum()), share=round(float((labels == g).mean()), 4),
                     highlights=_highlights(ctx, frame, labels == g, scaled))
        for position, g in enumerate(order, start=1)
    ]
    coverage = "" if frame.height == table.height else f" {plural(table.height - frame.height, 'row')} with gaps left out."
    reason = f"{k} groups stayed the same across repeated samples.{coverage}"
    view = SegmentsView(eligible=True, reason=reason, method=f"K-means on {len(names)} scaled numeric columns", row_count=frame.height,
                        stability=round(stability, 4), fields=names, groups=groups)
    return _result(ctx, table, view, left_out, Decision(rule_id="SEG-002", subject=ctx.node_id, outcome="groups_found", reason=reason, facts=facts))


def _result(ctx: JobContext, table: Table, view: SegmentsView, left_out: list[str], decision: Decision) -> JobResult:
    decisions = [decision]
    if left_out:
        decisions.append(Decision(
            rule_id="SEG-003", subject=ctx.node_id, outcome="left_out",
            reason="Outcomes, IDs, private columns, text and mostly empty columns are not used to form groups.", facts={"columns": left_out},
        ))
    ctx.progress(1.0, "done")
    return JobResult(
        status=StageStatus.PASS if view.eligible else StageStatus.WARN,
        outputs=[write_json(ctx, "segments.json", view, ArtifactKind.SEGMENTS, port="segments")],
        rows=conserved(input=table.height, output=table.height),
        checks=[Check(rule_id=decision.rule_id, label="Groups are supported by the data", passed=view.eligible, detail=view.reason)],
        warnings=[] if view.eligible else [view.reason], decisions=decisions,
        metrics={"rows": view.row_count, "groups": len(view.groups), "stability": view.stability},
    )
