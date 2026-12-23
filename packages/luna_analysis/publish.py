"""Publish: collect stage receipts into a summary and, when permitted, a cleaned CSV."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import polars as pl

from luna_domain.contracts import Sensitivity
from luna_domain.jobs import JobContext
from luna_domain.receipts import ArtifactKind, Decision, JobResult, OutputFile, StageStatus
from luna_domain.views import Finding, InsightsView, ModelView, SegmentsView, SummaryView

FORMULA_START = "^[=+\\-@\t\r]"


def _view(ctx: JobContext, suffix: str, model: Any) -> Any:
    for path in ctx.inputs.get("evidence", []):
        if path.name.endswith(suffix):
            return model.model_validate_json(path.read_text(encoding="utf-8"))
    return None


def _table(ctx: JobContext) -> Path | None:
    return next((p for p in ctx.inputs.get("evidence", []) if p.suffix == ".parquet"), None)


def write_cleaned_csv(table: Path, target: Path) -> int:
    """Typed values plus a status column for any field with gaps. Text that a spreadsheet
    would run as a formula is prefixed with an apostrophe."""
    frame = pl.scan_parquet(table)
    names = frame.collect_schema().names()
    base = [n for n in names if not n.startswith("_luna_") and not n.endswith(("__raw", "__status"))]
    statuses = [f"{n}__status" for n in base if f"{n}__status" in names]
    if statuses:
        gaps = frame.select([(pl.col(s) != "ok").any().alias(s) for s in statuses]).collect().row(0, named=True)
        statuses = [s for s in statuses if gaps[s]]
    data = frame.select(base + statuses).collect()
    text = [n for n, t in data.schema.items() if t == pl.String]
    data = data.with_columns([
        pl.when(pl.col(n).str.contains(FORMULA_START)).then(pl.lit("'") + pl.col(n)).otherwise(pl.col(n)).alias(n) for n in text
    ])
    data.rename({n: "'" + n for n in data.columns if n[:1] in "=+-@"}).write_csv(target)
    return data.height


def _stage(stages: list[dict], kind: str) -> dict | None:
    return next((s for s in stages if s["kind"] == kind and s["receipt"]), None)


def _rows(stage: dict | None) -> dict:
    return (stage or {}).get("receipt", {}).get("rows") or {} if stage else {}


def run(ctx: JobContext) -> JobResult:
    stages: list[dict] = ctx.context.get("stages", [])
    inspected, resolved = _stage(stages, "inspect"), _stage(stages, "deduplicate")
    source = _rows(inspected).get("input", 0)
    rejected = _rows(inspected).get("rejected", 0)
    merged, quarantined = _rows(resolved).get("merged", 0), _rows(resolved).get("quarantined", 0)
    analyzed = _rows(resolved).get("output", _rows(inspected).get("output", 0))
    findings: list[Finding] = []

    if resolved and merged:
        findings.append(Finding(title=f"{merged:,} repeated events merged", node_id=resolved["node_id"], tone="neutral",
                                detail="Each had the same ID and the same facts as a record that was kept."))
    if resolved and quarantined:
        findings.append(Finding(title=f"{quarantined:,} conflicting records held back", node_id=resolved["node_id"], tone="attention",
                                detail="They share an ID but disagree on the facts. They are not in the results and were not deleted."))
    if inspected and rejected:
        findings.append(Finding(title=f"{rejected:,} unreadable rows set aside", node_id=inspected["node_id"], tone="attention",
                                detail="They could not be read as complete records. The reject file gives a reason for each."))

    insights = _view(ctx, "insights.json", InsightsView)
    explore = _stage(stages, "explore")
    if insights and explore:
        findings += [Finding(title=c.title, detail=f"Based on {c.denominator:,} {c.denominator_label}.", node_id=explore["node_id"], tone="neutral")
                     for c in insights.charts[:3]]
    segments = _view(ctx, "segments.json", SegmentsView)
    segment = _stage(stages, "segment")
    if segments and segment and segments.eligible:
        findings.append(Finding(title=f"{len(segments.groups)} groups of similar rows found", detail=segments.reason, node_id=segment["node_id"], tone="neutral"))

    model: ModelView | None = None
    if ctx.context.get("model_view"):
        model = ModelView.model_validate(ctx.context["model_view"])
    export = next((s for s in stages if s["kind"] == "export"), None)
    train = next((s for s in stages if s["kind"] == "train"), None)
    if not ctx.context.get("requested_model"):
        outcome, reason = "not_requested", "No prediction objective was given, so no model was trained."
    elif model is None:
        outcome, reason = "ineligible", (train or {}).get("reason") or "Training did not run. See the plan for the reason."
    else:
        outcome, reason = model.outcome, model.outcome_reason
    if train and outcome != "not_requested":
        ready = outcome == "qualified" and export is not None and export["state"] == "completed"
        several = model is not None and sum(m.status == "ready" for m in model.models) > 1
        findings.insert(0, Finding(
            title=("Models ready to download" if several else "Model ready to download") if ready else "No model to download", node_id=(export if ready else train)["node_id"],
            tone="good" if ready else "attention", detail=reason,
        ))

    problems = [s for s in stages if s["state"] in ("failed", "skipped", "cancelled")]
    summary = SummaryView(
        headline=_headline(analyzed, source, outcome, export, problems), findings=findings, source_rows=source, analyzed_rows=analyzed,
        merged_rows=merged, quarantined_rows=quarantined, rejected_rows=rejected, model_outcome=outcome, model_reason=reason,  # type: ignore[arg-type]
    )
    (ctx.out_dir / "summary.json").write_text(summary.model_dump_json(), encoding="utf-8")
    outputs = [OutputFile(name="summary.json", kind=ArtifactKind.SUMMARY, media_type="application/json", sensitivity=Sensitivity.AGGREGATE, port="report")]
    decisions = []
    table = _table(ctx)
    wanted, allowed = ctx.params["include_cleaned_dataset"], ctx.policy.allow_cleaned_export
    if table and wanted and allowed:
        write_cleaned_csv(table, ctx.out_dir / "cleaned.csv")
        outputs.append(OutputFile(name="cleaned.csv", kind=ArtifactKind.CLEANED_CSV, media_type="text/csv", sensitivity=Sensitivity.RESTRICTED))
    else:
        why = ("Policy does not allow cleaned-data downloads." if not allowed else
               "This workflow does not offer it." if not wanted else "No cleaned table reached this stage.")
        decisions.append(Decision(rule_id="PUB-001", subject="cleaned dataset", outcome="withheld", reason=why))
    return JobResult(
        status=StageStatus.WARN if problems else StageStatus.PASS, outputs=outputs, decisions=decisions,
        warnings=[f"{len(problems)} stage(s) did not finish, so this summary is partial."] if problems else [],
    )


def _headline(analyzed: int, source: int, outcome: str, export: dict | None, problems: list) -> str:
    base = f"{analyzed:,} of {source:,} rows analyzed"
    if outcome == "qualified" and export and export["state"] == "completed":
        return f"{base}; a verified model is ready to download"
    if outcome == "not_requested":
        return f"{base}; descriptive results are ready"
    return f"{base}; no model was released" + (" and some stages did not finish" if problems else "")
