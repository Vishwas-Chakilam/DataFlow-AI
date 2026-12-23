---
name: missing-values
description: Handle gaps and dates that can be read two ways without guessing. Use on every first plan, for the standardize and missing stages.
---
# Missing values

Flag what is unknown and keep it visible. A gap is evidence, not something to tidy away.

## Procedure
1. Feed `standardize` from `inspect` and cite PLAN-010.
2. For each field with `ambiguous_date_fraction` above zero, cite PLAN-012 if `date_order_declared` is set, otherwise PLAN-011. Leave `standardize.date_order` empty in both cases.
3. Feed `missing` from `deduplicate`. Set `missing.max_missing_fraction` to `policy.max_missing_fraction` and cite PLAN-030.
4. If `train` is planned, set `missing.on_exceed=review`. Cite PLAN-031 for each field with `declared_feature` whose `null_fraction` is above the limit.
5. If `train` is not planned, set `missing.on_exceed=warn`. A descriptive run reports the gaps and carries on.
6. Give at most 12 field decisions per rule, worst first. Cover the rest in one decision about `run`.

## Gotchas
- Filling in a date order looks helpful but is a guess. The server rejects it with UNDECLARED_DATE_ORDER.
- Policy sets the highest limit. Going above it is rejected with POLICY_MISSINGNESS, and skipping the review before training with REVIEW_REQUIRED.
- The observation holds shares, not causes. Do not say why values are missing.

## Example
Facts not shown are ordinary.
```json
{
  "given": {
    "row_count": 1200,
    "columns": [
      {"alias": "c1", "logical_type": "date", "distinct_count": 300, "ambiguous_date_fraction": 0.2},
      {"alias": "c2", "logical_type": "date", "distinct_count": 280, "ambiguous_date_fraction": 0.1, "date_order_declared": true},
      {"alias": "c3", "logical_type": "category", "distinct_count": 6, "null_fraction": 0.55}
    ]
  },
  "settings": {"standardize": {"date_order": {}}, "missing": {"max_missing_fraction": 0.4, "on_exceed": "warn"}},
  "decisions": [["PLAN-010", "standardize"], ["PLAN-011", "c1"], ["PLAN-012", "c2"], ["PLAN-030", "missing"]]
}
```
More than half of the last field is missing, but no model will use it, so it is reported and nothing waits.
