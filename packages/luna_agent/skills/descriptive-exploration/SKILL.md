---
name: descriptive-exploration
description: Plan charts and decide whether segments are worthwhile. Use on a first plan when has_prediction_contract is false.
---
# Descriptive exploration

Show what the records say, with enough rows behind each figure. Group rows only when groups could be stable.

## Procedure
1. Feed `explore` from `deduplicate`, not from `missing`, so that a hold on gaps does not stop the charts. Cite PLAN-040.
2. Set `explore.min_group_size` to 10 or `policy.min_group_size`, whichever is larger.
3. Count the fields that `segment` could use. A usable field has all of these:
   - `logical_type` is a number or an integer, and `sensitivity` is not sensitive.
   - It is not flagged `is_event_id`, `is_order`, `is_group`, `is_target` or `is_prediction_time`.
   - `distinct_count` is at least 5, and `null_fraction` is within `policy.max_missing_fraction`.
4. Decide on `segment`, in this order:
   - Fewer than 2 usable fields: leave it out, PLAN-052.
   - `row_count` is below 200: leave it out, PLAN-053.
   - Otherwise feed it from `deduplicate`, use the same group size, and cite PLAN-050.
5. Leave out `train` and `export`. Cite PLAN-061 on `train` and PLAN-082 on `export`.
6. Finish with `publish` and cite PLAN-090. Set `publish.include_cleaned_dataset` to match `policy.allow_cleaned_export`, and cite PLAN-091 when it is false.

## Gotchas
- An ID made of digits still counts as an ID, not as a number.
- A group smaller than policy allows must stay hidden. The server rejects it with POLICY_GROUP_SIZE.
- An association is not a cause. Do not describe it as one, and do not name a segment before it has been measured.

## Example
Facts not shown are ordinary.
```json
{
  "given": {
    "row_count": 640,
    "columns": [
      {"alias": "c1", "logical_type": "integer", "distinct_count": 640, "is_event_id": true},
      {"alias": "c2", "logical_type": "number", "distinct_count": 500},
      {"alias": "c3", "logical_type": "integer", "distinct_count": 3},
      {"alias": "c4", "logical_type": "category", "distinct_count": 8}
    ]
  },
  "absent": ["segment", "train"],
  "settings": {"explore": {"min_group_size": 10}, "publish": {"include_cleaned_dataset": true}},
  "decisions": [["PLAN-040", "explore"], ["PLAN-052", "segment"], ["PLAN-061", "train"], ["PLAN-082", "export"], ["PLAN-090", "publish"]]
}
```
Three fields hold numbers, but one is an ID and one has only three values. That leaves one usable field.
