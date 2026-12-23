"""Findings: the most useful things this data shows, each as a sentence with a chart. None touches the outcome."""

from __future__ import annotations

from collections import Counter

import polars as pl

from luna_domain import fields
from luna_domain.contracts import WITH_OUTCOME
from luna_domain.jobs import JobContext
from luna_domain.receipts import ArtifactKind, Check, Decision, JobResult, StageStatus
from luna_domain.views import (
    AboutView,
    AmountFact,
    Axis,
    ChartRow,
    ChartSpec,
    GapFact,
    InsightsView,
)

from .common import Table, conserved, job, plural, tokens, write_json
from .drawing import Drawing
from .measure import MIN_VALUES, Answer, Board, lower, rounded

MAX_NUMBERS, MAX_GROUPS, MAX_PAIRS = 24, 12, 8
MIN_SUPPORT = 0.2  # a finding must rest on at least this share of the records
SAME_TOPIC, SAME_COLUMN = 0.35, 0.2  # each repeat of a topic or a column ranks lower, so the set stays varied


def _same_thing(a: str, b: str) -> bool:
    """“days_late” and “late_payment” describe one fact, so a link between them says nothing new."""
    common = {"date", "total", "number", "type", "code", "name", "id", "per", "of", "the", "in"}
    return bool((set(tokens(a)) & set(tokens(b))) - common)


class _Findings:
    def __init__(self, board: Board):
        self.board, table = board, board.table
        usable = [c for c in board.numbers if (lambda v: v.len() - v.null_count() >= MIN_VALUES and v.n_unique() > 2)(board.number(c))]
        # numbers that add up say most about a business, then the most complete ones
        usable.sort(key=lambda c: (board.meanings[c].use != "add_up", board.unit(c) is None, board.number(c).null_count(), table.columns.index(c)))
        groups = [c for c in board.groups if board.category(c).drop_nulls().n_unique() > 1]
        groups.sort(key=lambda c: (board.category(c).drop_nulls().n_unique() > 12, board.category(c).null_count(), table.columns.index(c)))
        self.too_wide = len(usable) > MAX_NUMBERS or len(groups) > MAX_GROUPS
        self.numbers, self.groups = usable[:MAX_NUMBERS], groups[:MAX_GROUPS]
        self.adding = [c for c in self.numbers if board.meanings[c].use == "add_up"]
        self.found: list[ChartSpec] = []
        self.known: dict[str, Answer | None] = {}

    def ask(self, **question) -> Answer | None:
        q = Drawing(**question)
        key = q.model_dump_json()
        if key not in self.known:
            self.known[key] = self.board.answer(q)
        return self.known[key]

    def add(self, answer: Answer | None, *, weight: float = 1.0) -> None:
        if answer and answer.clear and answer.support >= MIN_SUPPORT:
            score = weight * (0.4 + 0.6 * min(1.0, answer.effect)) * min(1.0, answer.support) * (0.7 if answer.chart.evidence == "thin" else 1)
            self.found.append(answer.chart.model_copy(update={"score": round(score, 4)}))

    def over_time(self) -> None:
        if self.board.time:
            self.add(self.ask(how="count", over_time=True), weight=0.95)
            for column in self.numbers:
                if column in self.adding:
                    self.add(self.ask(how="sum", measure=column, over_time=True), weight=1.05)
                self.add(self.ask(how="median", measure=column, over_time=True), weight=0.9)

    def by_group(self) -> None:
        for group in self.groups:
            self.add(self.ask(how="count", split=group), weight=0.9)
            for column in self.numbers:
                if _same_thing(column, group):
                    continue
                if column in self.adding:
                    self.add(self.ask(how="sum", measure=column, split=group), weight=1.05)
                self.add(self.ask(how="median", measure=column, split=group))

    def one_number(self) -> None:
        for column in self.numbers:
            self.add(self.ask(how="spread", measure=column), weight=0.85)

    def together(self) -> None:
        """Pairs of numbers that move together, strongest first. Each is shown as one number across ranges of the other."""
        columns, pairs = self.numbers[:MAX_PAIRS], []
        for i, a in enumerate(columns):
            for b in columns[i + 1:]:
                if _same_thing(a, b):
                    continue
                pair = pl.DataFrame({"a": self.board.number(a), "b": self.board.number(b)}).drop_nulls()
                if pair.height >= max(MIN_VALUES, self.board.smallest):
                    rho = pair.select(pl.corr("a", "b", method="spearman")).item()
                    if rho is not None and abs(rho) >= 0.2:
                        pairs.append((abs(rho), b, a))
        for _, split, measure in sorted(pairs, reverse=True)[:3]:
            self.add(self.ask(how="median", measure=measure, split=split))

    def rank(self, most: int) -> list[ChartSpec]:
        topics: Counter[str | None] = Counter()
        columns: Counter[str] = Counter()

        def worth(chart: ChartSpec) -> float:
            return chart.score / (1 + SAME_TOPIC * topics[chart.topic] + SAME_COLUMN * sum(columns[c] for c in chart.source_columns))

        waiting, chosen = list(self.found), []
        while waiting and len(chosen) < most:
            best = max(waiting, key=lambda c: (worth(c), c.id))
            waiting.remove(best)
            chosen.append(best.model_copy(update={"score": round(worth(best), 4)}))
            topics[best.topic] += 1
            columns.update(best.source_columns)
        return chosen


def _row_meaning(board: Board) -> tuple[str | None, bool, str]:
    """(what one row is, whether that is a guess, why)."""
    data, contract, table = board.ctx.data_contract, board.ctx.prediction_contract, board.table
    if data.row_meaning:
        return data.row_meaning, False, "Someone in your organization said so."
    if contract:
        return contract.prediction_unit, False, "This is what one prediction is about, as set for this run."

    def thing(column: str) -> str:
        return " ".join(w for w in tokens(column) if w not in ("id", "ids", "uuid", "guid", "no", "number", "key", "code", "ref", "reference"))

    generic = {"event", "row", "record", "line", "entry", "item", ""}
    if data.event_id_column and (word := thing(data.event_id_column)) not in generic:
        return f"one {word}", True, f"“{data.event_id_column}” was chosen as the ID of a record, so its name was used."
    for column in table.columns:
        if table.type(column) == "identifier" and table.sensitivity(column)[0] == "none" and (word := thing(column)) not in generic:
            values = table.typed(column).drop_nulls()
            if len(values) >= 0.99 * table.height and table.height > 1 and values.n_unique() == len(values):
                return f"one {word}", True, f"Every record has a different “{column}”."
    return None, True, "No column identifies a record."


def about(board: Board, findings: _Findings) -> AboutView:
    table, gaps, usable, cells, full = board.table, [], 0, 0, 0
    for column in table.columns:
        status = dict(table.status(column).value_counts().iter_rows())
        good = status.get(fields.OK, 0) + status.get(fields.INAPPLICABLE, 0)
        usable, cells, full = usable + good, cells + table.height, full + (good == table.height)
        if good < table.height:
            gaps.append(GapFact(label=board.label(column), share=round(1 - good / table.height, 4)))
    gaps.sort(key=lambda g: (-g.share, g.label))
    amounts = []
    for column in findings.numbers[:6]:
        values, meaning = board.number(column).drop_nulls(), board.meanings[column]
        low, middle, high = (float(values.quantile(q, interpolation="linear")) for q in (0.25, 0.5, 0.75))  # type: ignore[arg-type]
        total = float(values.sum())
        amounts.append(AmountFact(column=column, label=meaning.label, unit=meaning.unit, records=len(values), typical=rounded(middle), middle_low=rounded(low), middle_high=rounded(high),
                                  total=rounded(total) if meaning.use == "add_up" and abs(total) < float("inf") else None))
    row, guessed, why = _row_meaning(board)
    dates = board.dates() if board.time else None
    charts = [findings.ask(how="count", over_time=True) if board.time else None]
    main, group = next(iter(findings.adding), None), next(iter(findings.groups), None)
    if main:
        charts.append(findings.ask(how="sum", measure=main, split=group) if group else findings.ask(how="spread", measure=main))
    elif group:
        charts.append(findings.ask(how="count", split=group))
    elif findings.numbers:
        charts.append(findings.ask(how="spread", measure=findings.numbers[0]))
    return AboutView(
        row_meaning=row, row_guessed=guessed, row_why=why, row_count=table.height, column_count=len(table.columns), time_label=board.label(board.time) if board.time else None,
        time_start=dates.min().isoformat() if dates is not None else None, time_end=dates.max().isoformat() if dates is not None else None,  # type: ignore[union-attr]
        complete_share=round(usable / cells, 6) if cells else 1.0, full_columns=full, gaps=gaps[:5], amounts=amounts, groups=[board.label(c) for c in findings.groups[:6]],
        meanings=list(board.meanings.values()), charts=[a.chart for a in charts if a],
    )


def since(board: Board, now: AboutView, before: AboutView) -> list[Answer]:
    """How the main totals differ from the previous run. Works from its stored totals, so its rows are not needed."""
    found = []
    earlier = {a.column: a for a in before.amounts}
    for fact in now.amounts:
        old = earlier.get(fact.column)
        if old is None or old.total is None or fact.total is None or old.unit != fact.unit:
            continue
        name, change = lower(fact.label), fact.total - old.total
        relative = change / old.total if old.total > 0 and fact.total >= 0 else None
        if relative is not None and abs(relative) < 0.005:
            title = f"Total {name} is about the same as in the previous run"
        else:
            size = f"{abs(relative):.0%} {'higher' if change > 0 else 'lower'}" if relative is not None and abs(relative) < 10 else "higher" if change > 0 else "lower"
            title = f"Total {name} is {size} than in the previous run"
        caveat = None
        spans = [(v.time_start, v.time_end) for v in (before, now)]
        if spans[0] != spans[1] and all(all(s) for s in spans):
            caveat = "The two runs cover different dates, so part of the change comes from that."
        records = now.row_count - before.row_count
        found.append(Answer(ChartSpec(
            id=f"change-{'-'.join(tokens(fact.column))[:40] or 'total'}", topic="change", kind="bar", title=title,
            detail=f"It was {board.amount(fact.column, old.total)} and is now {board.amount(fact.column, fact.total)}. "
                   + (f"There are {plural(abs(records), 'record')} {'more' if records > 0 else 'fewer'} than before." if records else "The number of records is the same."),
            question=f"How did total {name} change since the previous run?", x=Axis(field="run", label="Run", type="nominal"),
            y=Axis(field=fact.column, label=f"Total {name}", unit=fact.unit, type="quantitative"),
            rows=[ChartRow(x="Previous run", y=old.total, n=old.records), ChartRow(x="This run", y=fact.total, n=fact.records)],
            denominator=fact.records, denominator_label=f"records with a usable {name}", caveat=caveat, score=0, source_columns=[fact.column],
            method="Sum of the values in each run's cleaned table.",
        ), min(1.0, 0.5 + 2 * abs(relative)) if relative is not None else 0.7, 1.0))
    return found[:2]


def findings_of(ctx: JobContext, table: Table) -> tuple[InsightsView, _Findings]:
    if ctx.prediction_contract:
        table.require(ctx.prediction_contract.target_column)
    ctx.progress(0.05, "loading_columns")
    board = Board(ctx, table)
    findings = _Findings(board)
    ctx.progress(0.3, "measuring_patterns")
    findings.over_time()
    findings.one_number()
    ctx.progress(0.6, "comparing_groups")
    findings.by_group()
    findings.together()
    summary = about(board, findings)
    if ctx.context.get("previous"):
        for answer in since(board, summary, AboutView.model_validate(ctx.context["previous"])):
            findings.add(answer, weight=1.1)
    ctx.progress(0.9, "ranking_charts")
    charts = findings.rank(ctx.params["max_charts"])

    contract, skipped = ctx.prediction_contract, []
    if contract and contract.task in WITH_OUTCOME:
        skipped.append(Decision(
            rule_id="EXP-001", subject=contract.target_column, outcome="skipped",
            reason="What goes with the outcome is reported by the model stage, using training data only, so the final test stays fair.",
        ))
    if board.later:
        skipped.append(Decision(
            rule_id="EXP-004", subject=ctx.node_id, outcome="skipped",
            reason="These columns are probably filled in after the outcome and can reveal it, so they are not charted.", facts={"columns": board.later},
        ))
    if board.private:
        skipped.append(Decision(
            rule_id="EXP-002", subject=ctx.node_id, outcome="skipped",
            reason="Personal, sensitive, ID and free-text columns are not charted.", facts={"columns": board.private},
        ))
    if not charts:
        skipped.append(Decision(
            rule_id="EXP-005", subject=ctx.node_id, outcome="skipped",
            reason=f"No column has enough usable values. A chart needs groups of at least {board.smallest} records.", facts={"rows": table.height},
        ))
    if len(findings.found) > len(charts) or findings.too_wide:
        skipped.append(Decision(
            rule_id="EXP-006", subject=ctx.node_id, outcome="limited", reason="Only the most useful findings are shown. Use the explorer for the rest.",
            facts={"shown": len(charts), "found": len(findings.found), "all_columns_checked": not findings.too_wide},
        ))
    return InsightsView(row_count=table.height, scope=f"All {plural(table.height, 'record')} that reached this stage", charts=charts, skipped=skipped, about=summary), findings


@job
def run(ctx: JobContext) -> JobResult:
    table = Table(ctx)
    view, findings = findings_of(ctx, table)
    warnings = [] if view.charts else ["There is not enough usable data to chart."]
    hidden = sum(c.suppressed_groups for c in view.charts)
    ctx.progress(1.0, "done")
    return JobResult(
        status=StageStatus.WARN if warnings else StageStatus.PASS,
        outputs=[write_json(ctx, "insights.json", view, ArtifactKind.INSIGHTS, port="insights")],
        rows=conserved(input=table.height, output=table.height),
        checks=[Check(rule_id="EXP-003", label="Small groups are hidden", passed=True,
                      detail=f"{hidden} hidden; the smallest group shown has {findings.board.smallest} records.")],
        warnings=warnings, decisions=view.skipped, metrics={"rows": table.height, "charts": len(view.charts), "hidden_groups": hidden},
    )
