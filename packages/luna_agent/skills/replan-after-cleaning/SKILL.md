---
name: replan-after-cleaning
description: Decide whether cleaning results still support the remaining stages. Use only when phase is replan.
---
# Replan after cleaning

Cleaning can remove labels that the first plan relied on. Check them again. Change nothing else.

## Procedure
1. Start from `current_graph`. Stages in `finished_nodes` keep their settings and inputs.
2. If there is no `train` stage, or it is in `finished_nodes`, resubmit the same graph and cite PLAN-100 on `run`.
3. Read `labeled_rows` and `minority_rows` in `stage_facts` under the `missing` stage. They replace the earlier counts. Keep the earlier count when one is absent.
4. Apply the prediction checks to the new counts: PLAN-062 below `policy.min_labeled_rows`, PLAN-063 below `policy.min_minority_rows` for a yes-or-no outcome.
   - They pass: resubmit the same graph and cite PLAN-100 on `run`.
   - One fails: remove `train` and `export` with their connections. Cite PLAN-101 on `run`, the failed rule on `train`, and PLAN-082 on `export`.
5. Keep `publish`. It reports whatever evidence is left.

## Gotchas
- A finished stage cannot be edited, renamed or rewired. The server rejects it with FINISHED_STAGE_CHANGED.
- Adding stages to make up for the ones removed costs more, and a plan that costs more is rejected with REPLAN_BUDGET.
- Dropped training is not a failure. The descriptive results still stand.

## Example
Facts not shown are ordinary.
```json
{
  "given": {
    "phase": "replan", "row_count": 1500, "has_prediction_contract": true, "task": "binary",
    "labeled_rows": 260, "minority_rows": 80,
    "columns": [
      {"alias": "c1", "logical_type": "date", "distinct_count": 400, "is_prediction_time": true, "declared_feature": true},
      {"alias": "c2", "logical_type": "number", "distinct_count": 900, "declared_feature": true},
      {"alias": "c3", "logical_type": "boolean", "distinct_count": 2, "is_target": true}
    ],
    "finished_nodes": ["inspect", "profile", "standardize", "deduplicate", "missing"],
    "stage_facts": {"missing": {"labeled_rows": 180, "minority_rows": 61}}
  },
  "absent": ["train", "export"],
  "decisions": [["PLAN-101", "run"], ["PLAN-062", "train"], ["PLAN-082", "export"]]
}
```
The first plan had 260 labeled rows. Cleaning left 180, and policy asks for 200.
