---
name: prediction-readiness
description: Decide whether training is justified and how to hold out records. Use on a first plan when has_prediction_contract is true.
---
# Prediction readiness

A model is worth training only if the outcome is defined, enough rows carry it, and the test copies real use.

## Procedure
Go through these checks in order. At the first one that fails, leave out `train` and `export`, cite that rule on `train` and PLAN-082 on `export`.
1. `has_prediction_contract` is false: PLAN-061.
2. One of the flags `is_target`, `is_prediction_time` or `declared_feature` is on no field: PLAN-066. All three are needed.
3. `policy.allow_training` is false: PLAN-064.
4. `budget.max_memory_mb` is below the 1536 MB that `train` needs: PLAN-065.
5. `undeclared_outcome_rows` is above zero: PLAN-068. Some outcome values have no agreed meaning. The analyst must declare them.
6. `labeled_rows` is unknown: PLAN-067. It is below `policy.min_labeled_rows`: PLAN-062.
7. Unless `task` is a regression, `minority_rows` is unknown: PLAN-067. It is below `policy.min_minority_rows`: PLAN-063.

If every check passes:
- Feed `train` from `missing` and cite PLAN-060. Set `train.split=time` and cite PLAN-070.
- Try both candidates and cite PLAN-072. Use only the linear one and cite PLAN-073 when `budget.max_trials` is below 4, or when 1024 MB plus 128 bytes for each row and allowed field exceeds `budget.max_memory_mb`.
- Use 5 folds. Use 3 and cite PLAN-074 when fewer than 100 rows have the rarer outcome, or fewer than 100 are labeled for a regression.
- Add `export` and cite PLAN-080. If `policy.allow_model_export` is false, leave it out and cite PLAN-081.

Whether or not training is planned:
- Feed `explore` from `deduplicate`, with `explore.min_group_size` at 10 or `policy.min_group_size`, whichever is larger. Cite PLAN-040.
- If there is a prediction objective, leave out `segment` and cite PLAN-051.
- Finish with `publish` and cite PLAN-090. Set `publish.include_cleaned_dataset` to match `policy.allow_cleaned_export`, and cite PLAN-091 when it is false.

## Gotchas
- Only fields flagged `declared_feature` are used. You see no names, so you cannot tell whether an allowed field was recorded too late. The training stage checks that. Do not claim that a field is safe.
- Training just to see what happens is rejected with TRAINING_EVIDENCE.
- A random split lets later records help predict earlier ones (TIME_SPLIT_REQUIRED). Lowering `train.promotion_margin` or raising `export.tolerance` is rejected with QUALITY_BAR_LOWERED.
- Nothing has been measured yet, so do not promise accuracy.

## Example
Facts not shown are ordinary.
```json
{
  "given": {
    "row_count": 1500, "has_prediction_contract": true, "task": "binary", "labeled_rows": 1400, "minority_rows": 25,
    "columns": [
      {"alias": "c1", "logical_type": "date", "distinct_count": 400, "is_prediction_time": true, "declared_feature": true},
      {"alias": "c2", "logical_type": "number", "distinct_count": 900, "declared_feature": true},
      {"alias": "c3", "logical_type": "boolean", "distinct_count": 2, "is_target": true}
    ]
  },
  "absent": ["train", "export"],
  "decisions": [["PLAN-063", "train"], ["PLAN-082", "export"], ["PLAN-040", "explore"], ["PLAN-051", "segment"]]
}
```
There are plenty of labels, but only 25 rows have the rarer outcome and policy asks for 40.
