"""What changed between two runs of the same report. Works from stored aggregates only."""

from __future__ import annotations

from dataclasses import dataclass, field

from .contracts import DataContract, PredictionContract
from .views import (
    CleaningView,
    ColumnChange,
    ColumnProfile,
    ComparisonView,
    ControlTotalChange,
    CountChange,
    GapChange,
    MissingnessView,
    ModelChange,
    ModelView,
    PossibleRename,
    ProfileView,
    RunLabel,
    SummaryView,
)

GAP_POINTS = 0.02  # a gap share must move by at least this much to be reported
ROW_SWING = 0.25


@dataclass
class Evidence:
    label: RunLabel
    data_contract: DataContract
    prediction_contract: PredictionContract | None
    profile: ProfileView | None = None
    summary: SummaryView | None = None
    missingness: MissingnessView | None = None
    model: ModelView | None = None
    cleaning: list[CleaningView] = field(default_factory=list)

    @property
    def totals(self) -> dict[str, tuple[str | None, str]]:
        return {t.column: (t.unit, t.analyzed) for c in self.cleaning for t in c.totals}

    @property
    def gaps(self) -> dict[str, float]:
        if not self.missingness:
            return {}
        return {c.column: (c.absent + c.unknown + c.invalid + c.ambiguous) / c.denominator for c in self.missingness.columns if c.denominator}


def _renames(gone: list[ColumnProfile], new: list[ColumnProfile]) -> list[PossibleRename]:
    """A suggestion for a person to confirm. Nothing is renamed automatically."""
    found = []
    for old in gone:
        match = [c for c in new if c.position == old.position and c.logical_type == old.logical_type]
        if match:
            found.append(PossibleRename(before=old.name, after=match[0].name, reason="Same position and same type of values."))
    return found


def _settings(before: Evidence, after: Evidence) -> list[str]:
    changed = []
    for title, old, new in (("Data settings", before.data_contract, after.data_contract),
                            ("Prediction settings", before.prediction_contract, after.prediction_contract)):
        if old is None or new is None:
            if old is not new:
                changed.append(f"{title}: {'added' if old is None else 'removed'}")
            continue
        a, b = old.model_dump(mode="json"), new.model_dump(mode="json")
        changed += [f"{title}: {k.replace('_', ' ')}" for k in a if a[k] != b.get(k)]
    return changed


def _model(before: ModelView | None, after: ModelView | None) -> ModelChange | None:
    if before is None and after is None:
        return None

    def score(view: ModelView | None) -> float | None:
        # "PR-AUC" is the display name of the "pr_auc" entry, "Balanced accuracy" of "balanced_accuracy"
        return view.holdout_metrics.get(view.metric.lower().replace("-", "_").replace(" ", "_")) if view and view.metric else None

    same = before is not None and after is not None and before.metric == after.metric
    return ModelChange(
        metric=(after or before).metric if same or before is None or after is None else None,  # type: ignore[union-attr]
        outcome_before=before.outcome if before else None, outcome_after=after.outcome if after else None,
        score_before=score(before), score_after=score(after),
        note="Each score comes from that run's own held-out rows, so a small difference may not mean the model changed.",
    )


def compare(before: Evidence, after: Evidence) -> ComparisonView:
    if before.profile is None or after.profile is None or before.summary is None or after.summary is None:
        which = "earlier" if before.profile is None or before.summary is None else "newer"
        return ComparisonView(baseline=before.label, current=after.label, available=False,
                              reason=f"The {which} run has no finished report, or its data was deleted.")
    old, new = ({c.name: c for c in p.columns} for p in (before.profile, after.profile))
    gone, added = [c for n, c in old.items() if n not in new], [c for n, c in new.items() if n not in old]
    retyped = [ColumnChange(column=n, before=c.logical_type, after=new[n].logical_type)
               for n, c in old.items() if n in new and new[n].logical_type != c.logical_type]
    renames = _renames(gone, added)
    counts = [
        CountChange(key=key, label=label, before=getattr(before.summary, key), after=getattr(after.summary, key))
        for key, label in (("source_rows", "Rows in the file"), ("rejected_rows", "Unreadable rows set aside"), ("merged_rows", "Exact repeats merged"),
                           ("quarantined_rows", "Conflicting rows held back"), ("analyzed_rows", "Rows in the results"))
    ]
    balanced = all(s.source_rows == s.rejected_rows + s.merged_rows + s.quarantined_rows + s.analyzed_rows for s in (before.summary, after.summary))
    a, b = before.totals, after.totals
    totals = [
        ControlTotalChange(column=n, unit=(b.get(n) or a[n])[0], unit_changed=n in a and n in b and a[n][0] != b[n][0],
                           before=a[n][1] if n in a else None, after=b[n][1] if n in b else None)
        for n in [*b, *(n for n in a if n not in b)]
    ]
    totals.sort(key=lambda t: t.unit is None)
    gaps = [GapChange(column=n, before=before.gaps[n], after=share) for n, share in after.gaps.items()
            if n in before.gaps and abs(share - before.gaps[n]) >= GAP_POINTS]
    gaps.sort(key=lambda g: -abs(g.after - g.before))
    settings = _settings(before, after)

    attention = []
    renamed = {r.before for r in renames}
    attention += [f"“{r.before}” is gone and “{r.after}” is new. Check whether it was renamed." for r in renames]
    attention += [f"“{c.name}” was in the earlier file and is missing now." for c in gone if c.name not in renamed]
    attention += [f"“{c.column}” was read as {c.before} and is now read as {c.after}." for c in retyped]
    attention += [f"“{t.column}” has a different unit, so its totals cannot be compared." for t in totals if t.unit_changed]
    if not balanced:
        attention.append("The row counts do not add up in one of the runs.")
    first, second = before.summary.source_rows, after.summary.source_rows
    if first and abs(second - first) / first >= ROW_SWING:
        attention.append(f"The file has {abs(second - first) / first:.0%} {'more' if second > first else 'fewer'} rows than before.")
    if after.profile.schema_fingerprint == before.profile.schema_fingerprint and after.label.dataset_version_id == before.label.dataset_version_id:
        attention.append("Both runs read the same file, so only settings can differ.")
    return ComparisonView(
        baseline=before.label, current=after.label, available=True, settings_changed=settings,
        columns_added=[c.name for c in added], columns_removed=[c.name for c in gone], columns_retyped=retyped, possible_renames=renames,
        counts=counts, rows_balanced=balanced, totals=totals[:40], gaps=gaps[:20], model=_model(before.model, after.model), attention=attention,
        period_before=(before.profile.time_start, before.profile.time_end), period_after=(after.profile.time_start, after.profile.time_end),
        limits=["This compares totals and counts. It does not match individual records between the two files."],
    )
