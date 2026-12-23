"""Control totals reconcile with the source file, and two periods are explained correctly."""

from __future__ import annotations

import csv
import uuid
from decimal import Decimal

from luna_domain.compare import Evidence, compare
from luna_domain.contracts import DataContract
from luna_domain.views import ModelView, RunLabel, SummaryView


def evidence(stages, contract, version=None) -> Evidence:
    inspected, resolved = stages["inspect"].result.rows, stages["deduplicate"].result.rows
    summary = SummaryView(
        headline="", findings=[], source_rows=inspected.input, analyzed_rows=resolved.output, merged_rows=resolved.merged,
        quarantined_rows=resolved.quarantined, rejected_rows=inspected.rejected, model_outcome="not_requested", model_reason="",
    )
    label = RunLabel(run_id=uuid.uuid4(), dataset_version_id=version or uuid.uuid4(), dataset_name="invoices", dataset_version=1, finished_at=None)
    return Evidence(label, contract, None, stages["profile"].view("profile"), summary, stages["missing"].view("missingness"),
                    cleaning=[stages["deduplicate"].view("cleaning")])


def test_control_total_matches_an_independent_sum_of_the_file(invoices, fixtures_dir):
    total = next(t for t in invoices["deduplicate"].view("cleaning").totals if t.column == "amount")
    with (fixtures_dir / "invoices.csv").open(encoding="utf-8", newline="") as handle:
        texts = [r["amount"].replace(",", "") for r in csv.DictReader(handle) if r["amount"] and r["late_payment"] is not None]
    source = sum(Decimal(t) for t in texts if t.replace(".", "").isdigit())
    assert total.unit == "USD" and Decimal(total.source) == source
    assert Decimal(total.source) == Decimal(total.merged) + Decimal(total.held_back) + Decimal(total.analyzed)


def test_two_periods_are_explained(invoices, fixtures_dir, contracts, runner):
    runner.data = contracts[0]
    following = runner.chain(fixtures_dir / "invoices_next.csv", *invoices)
    before, after = evidence(invoices, contracts[0]), evidence(following, contracts[0])
    view = compare(before, after)
    assert view.available and view.rows_balanced and not view.settings_changed
    assert [(r.before, r.after) for r in view.possible_renames] == [("po_number", "purchase_order")]
    counts = {c.key: (c.before, c.after) for c in view.counts}
    assert counts["merged_rows"] == (120, 90) and counts["quarantined_rows"] == (18, 0) and counts["analyzed_rows"] == (2391, 2600)
    amount = view.totals[0]
    assert amount.column == "amount" and amount.unit == "USD" and Decimal(amount.after) > 0 and amount.after != amount.before
    assert view.period_before[0] < view.period_after[0]


def test_changed_units_and_settings_are_called_out(invoices, contracts):
    changed = contracts[0].model_copy(update={"units": {"amount": "EUR"}})
    before, after = evidence(invoices, contracts[0]), evidence(invoices, changed)
    after.cleaning = [c.model_copy(update={"totals": [t.model_copy(update={"unit": "EUR"}) for t in c.totals if t.column == "amount"]}) for c in after.cleaning]
    view = compare(before, after)
    assert view.settings_changed == ["Data settings: units"]
    assert next(t for t in view.totals if t.column == "amount").unit_changed
    assert any("different unit" in line for line in view.attention)


def test_totals_over_a_few_removed_rows_are_not_shown(runner, csv_file):
    runner.data = DataContract(event_id_column="k")
    path = csv_file("k,v\n" + "".join(f"E{i:03d},{i}.5\n" for i in range(60)) + "E001,999.5\n")
    total = runner.chain(path, "inspect", "standardize", "deduplicate")["deduplicate"].view("cleaning").totals[0]
    assert total.source is None and total.held_back is None and Decimal(total.analyzed) == sum(Decimal(f"{i}.5") for i in range(60) if i != 1)


def test_model_scores_are_compared_by_their_own_metric(invoices, contracts):
    before, after = evidence(invoices, contracts[0]), evidence(invoices, contracts[0])
    before.model = ModelView(outcome="qualified", outcome_reason="", metric="PR-AUC", holdout_metrics={"roc_auc": 0.9, "pr_auc": 0.81})
    after.model = before.model.model_copy(update={"holdout_metrics": {"roc_auc": 0.9, "pr_auc": 0.78}})
    change = compare(before, after).model
    assert (change.metric, change.score_before, change.score_after) == ("PR-AUC", 0.81, 0.78)


def test_deleted_or_unfinished_evidence_is_said_plainly(invoices, contracts):
    before, after = evidence(invoices, contracts[0]), evidence(invoices, contracts[0])
    before.profile = None
    view = compare(before, after)
    assert not view.available and "earlier" in view.reason
