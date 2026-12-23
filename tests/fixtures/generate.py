"""Reproducible synthetic data. No real customers, invoices or people.

    uv run python tests/fixtures/generate.py [output_dir]

Writes:
  invoices.csv         Input A: event ID, repeats, conflicts, mixed dates, post-outcome fields
  invoices_new.csv     Rows to score with a downloaded bundle, incl. nulls and an unseen category
  invoices_next.csv    The next period's export of Input A, with one column renamed at the source
  field_notes.csv      Input B: unknown grain, sparse columns, no prediction objective
  invoices.contract.json   The declared data and prediction contracts for Input A
  invoices.expected.json   Ground-truth counts the tests compare against
"""

from __future__ import annotations

import csv
import json
import math
import random
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

# Appears in cell values only. Tests search history, logs and events for it.
CANARY = "LUNA-CANARY-7f3a"

INVOICE_COLUMNS = [
    "event_id", "ingested_at", "invoice_id", "customer_id", "region", "industry", "channel", "issue_date",
    "due_date", "payment_terms_days", "amount", "currency", "prior_late_count", "po_number", "closed_date",
    "days_late", "contact_email", "note", "late_payment",
]
FEATURES = [
    "region", "industry", "channel", "issue_date", "due_date", "payment_terms_days", "amount", "prior_late_count",
]


def _format_date(rng: random.Random, value: date) -> str:
    style = rng.random()
    if style < 0.70:
        return value.isoformat()
    if style < 0.85:
        return value.strftime("%d %b %Y")
    return value.strftime("%d/%m/%Y")


def _format_amount(rng: random.Random, value: float) -> str:
    roll = rng.random()
    if roll < 0.05:
        return ""
    if roll < 0.07:
        return "N/A"
    if roll < 0.075:
        return "see note"
    if roll < 0.30:
        return f"{value:,.2f}"
    return f"{value:.2f}"


def invoices(rng: random.Random, count: int, start: date, first: int = 0) -> list[dict[str, str]]:
    customers = [
        {
            "id": f"CUST-{i:04d}",
            "region": rng.choices(["North", "South", "East", "West"], [4, 3, 2, 2])[0],
            "industry": rng.choices(["Retail", "Construction", "Healthcare", "Logistics", "Software"], [5, 3, 3, 2, 2])[0],
            "risk": rng.gauss(0, 0.8),
            "late": 0,
        }
        for i in range(260)
    ]
    rows = []
    for i in range(count):
        customer = rng.choice(customers)
        issued = start + timedelta(days=int(i * 540 / count), hours=0)
        terms = rng.choices([15, 30, 45, 60], [2, 5, 2, 2])[0]
        amount = round(math.exp(rng.gauss(7.2, 0.9)), 2)
        logit = (
            -1.75 + customer["risk"] + 0.55 * min(customer["late"], 5) + (0.8 if customer["industry"] == "Construction" else 0)
            + (0.5 if terms >= 45 else 0) + 0.35 * (math.log(amount) - 7.2)
        )
        late = rng.random() < 1 / (1 + math.exp(-logit))
        days_late = rng.randint(1, 45) if late else -rng.randint(0, 10)
        due = issued + timedelta(days=terms)
        n = first + i
        rows.append({
            "event_id": f"EVT-{n:06d}",
            "ingested_at": datetime(issued.year, issued.month, issued.day, rng.randint(6, 20), rng.randint(0, 59)).isoformat() + "Z",
            "invoice_id": f"INV-{n:06d}",
            "customer_id": customer["id"],
            "region": customer["region"] if rng.random() > 0.02 else rng.choice(["unknown", ""]),
            "industry": customer["industry"],
            "channel": rng.choice(["portal", "email", "edi", " Portal "]),
            "issue_date": _format_date(rng, issued),
            "due_date": _format_date(rng, due),
            "payment_terms_days": str(terms),
            "amount": _format_amount(rng, amount),
            "currency": "USD",
            "prior_late_count": str(customer["late"]),
            "po_number": f"{rng.randint(0, 99999):07d}" if rng.random() > 0.3 else "",
            "closed_date": (due + timedelta(days=days_late)).isoformat(),
            "days_late": str(days_late),
            "contact_email": f"ap{rng.randint(1, 900)}@example.invalid",
            "note": rng.choice(["", "", "", "call before delivery", '=HYPERLINK("http://example.invalid","open")', CANARY]),
            "late_payment": ("yes" if late else "no") if rng.random() > 0.03 else "",
        })
        customer["late"] += int(late)
    return rows


def write_csv(path: Path, columns: list[str], rows: list[dict[str, str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, columns, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def generate(out: Path) -> dict[str, int]:
    out.mkdir(parents=True, exist_ok=True)
    rng = random.Random(20260101)
    base = invoices(rng, 2400, date(2024, 7, 1))

    repeats = []
    for row in rng.sample(base, 120):  # the same event delivered twice
        again = dict(row)
        again["ingested_at"] = (datetime.fromisoformat(row["ingested_at"][:-1]) + timedelta(hours=rng.randint(1, 72))).isoformat() + "Z"
        repeats.append(again)
    repeated = {r["event_id"] for r in repeats}
    conflicts = []
    for row in rng.sample([r for r in base if r["event_id"] not in repeated], 9):  # same ID, different facts
        other = dict(row)
        other["amount"] = "99999.00"
        other["customer_id"] = "CUST-9999"
        conflicts.append(other)

    rows = base + repeats + conflicts
    order = list(range(len(rows)))
    rng.shuffle(order)
    path = out / "invoices.csv"
    write_csv(path, INVOICE_COLUMNS, [rows[i] for i in order])
    malformed = [f"EVT-BAD{i},2025-01-01T00:00:00Z,INV-BAD{i},{CANARY},too,few" for i in range(6)]
    with path.open("a", newline="", encoding="utf-8") as handle:
        handle.write("\n".join(malformed) + "\n")

    fresh = invoices(random.Random(77), 12, date(2026, 1, 5), first=900000)
    for row in fresh:
        for column in ("late_payment", "closed_date", "days_late"):
            row.pop(column)
    fresh[0]["region"] = "Antarctica"
    fresh[1]["amount"] = ""
    fresh[2].update({c: "" for c in FEATURES})
    write_csv(out / "invoices_new.csv", [c for c in INVOICE_COLUMNS if c in fresh[3]], fresh)

    later = random.Random(31)
    following = invoices(later, 2600, date(2024, 11, 1), first=100000)
    for row in later.sample(following, 90):
        following.append(row | {"ingested_at": row["ingested_at"][:11] + "23:59:00Z"})
    write_csv(out / "invoices_next.csv", ["purchase_order" if c == "po_number" else c for c in INVOICE_COLUMNS],
              [{("purchase_order" if k == "po_number" else k): v for k, v in row.items()} for row in following])

    notes = []
    sites = ["Harbor", "Mill", "Quarry", "Depot"]
    for _i in range(640):
        site = rng.choice(sites)
        notes.append({
            "site": site,
            "visit": (date(2025, 1, 1) + timedelta(days=rng.randint(0, 300))).strftime("%d/%m/%Y" if rng.random() < 0.4 else "%Y-%m-%d"),
            "reading": f"{rng.gauss(40 + 8 * sites.index(site), 6):.1f}" if rng.random() > 0.35 else "",
            "pressure": f"{rng.gauss(101, 2):.2f}" if rng.random() > 0.82 else rng.choice(["", "n/a"]),
            "inspector_code": f"{rng.randint(0, 40):04d}",
            "remarks": rng.choice(["", "", "", "checked", CANARY]) if rng.random() < 0.2 else "",
            "legacy_ref": "",
        })
    notes += [dict(n) for n in rng.sample(notes, 14)]  # identical rows that may both be valid
    write_csv(out / "field_notes.csv", list(notes[0]), notes)

    contract = {
        "data_contract": {
            "event_id_column": "event_id", "order_column": "ingested_at",
            "date_order": {"issue_date": "day_first", "due_date": "day_first"}, "units": {"amount": "USD"},
        },
        "prediction_contract": {
            "task": "binary", "prediction_unit": "one issued invoice", "target_column": "late_payment",
            "positive_label": "yes", "prediction_time_column": "issue_date", "horizon_days": 90,
            "feature_columns": FEATURES, "group_column": "customer_id",
            "cost_false_positive": 1.0, "cost_false_negative": 3.0,
        },
    }
    (out / "invoices.contract.json").write_text(json.dumps(contract, indent=2) + "\n", encoding="utf-8")
    expected = {
        "source_rows": len(rows) + 6, "rejected": 6, "parsed_rows": len(rows), "merged": 120,
        "quarantined": 18, "resolved_rows": 2400 - 9,
    }
    (out / "invoices.expected.json").write_text(json.dumps(expected, indent=2) + "\n", encoding="utf-8")
    return expected


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent / "generated"
    print(json.dumps(generate(target)))
