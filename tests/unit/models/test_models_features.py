import numpy as np

from dataflow_model.features import MISSING, build_inputs, parse_fields, row_notes

SPEC = {
    "columns": [
        {"name": "amount", "kind": "number"}, {"name": "region", "kind": "category"},
        {"name": "due", "kind": "date", "date_order": "day_first"}, {"name": "issued", "kind": "date"},
    ],
    "features": [
        {"input": "f0", "op": "number", "column": "amount"}, {"input": "f1", "op": "missing_flag", "column": "amount"},
        {"input": "f2", "op": "category", "column": "region", "categories": ["north"]},
        {"input": "f3", "op": "days_between", "column": "due", "since": "issued"},
        {"input": "f4", "op": "month", "column": "due"}, {"input": "f5", "op": "weekday", "column": "due"},
    ],
}
COLUMNS = {
    "amount": ["1,250.50", "N/A", "see note", "1e300"],
    "region": [" North ", None, "unknown", "Mars"],
    "due": ["04/12/2025", "2025-12-05", "", "31/31/2025"],
    "issued": ["2025-10-05", "04/12/2025", "2025-01-01", "2025-01-01"],
}


def test_raw_text_becomes_model_inputs():
    inputs = {k: v[:, 0] for k, v in build_inputs(parse_fields(COLUMNS, SPEC), SPEC).items()}
    np.testing.assert_array_equal(inputs["f0"], np.array([1250.5, np.nan, np.nan, np.nan], dtype=np.float32))
    assert inputs["f1"].tolist() == [0, 1, 1, 1]
    assert inputs["f2"].tolist() == ["north", MISSING, MISSING, "mars"]
    np.testing.assert_array_equal(inputs["f3"], np.array([60, np.nan, np.nan, np.nan], dtype=np.float32))
    assert inputs["f4"].tolist() == ["12", "12", MISSING, MISSING]
    assert inputs["f5"].tolist() == ["thu", "fri", MISSING, MISSING]
    assert inputs["f0"].dtype == np.float32


def test_notes_name_columns_and_never_repeat_values():
    notes = row_notes(parse_fields(COLUMNS, SPEC), SPEC)
    assert notes[0] == ""
    assert notes[1] == "amount: missing; region: missing; issued: could not be read"
    assert notes[3] == "amount: could not be read; region: unknown category; due: could not be read"
    assert "Mars" not in " ".join(notes)
