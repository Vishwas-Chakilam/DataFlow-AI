---
name: grain-and-duplicates
description: Decide which repeated rows may be merged. Use on every first plan, before setting up the deduplicate stage.
---
# Grain and duplicates

Two equal-looking rows can both be real. Only a declared event ID says that they are one event.

## Procedure
1. Feed `deduplicate` from `standardize`.
2. Look for the field flagged `is_event_id`.
   - None: leave `deduplicate.key` and `deduplicate.order_by` empty. Repeats are counted, not merged. Cite PLAN-021 and stop here.
   - Found: set `deduplicate.key` to its alias. Cite PLAN-020 with `duplicate_event_rows`.
3. Look for the field flagged `is_order`.
   - Found: set `deduplicate.order_by` to its alias.
   - None: leave it empty. The first repeat in the file is kept. Cite PLAN-022.
4. If `conflicting_event_rows` is above zero, cite PLAN-023. Keep `deduplicate.on_conflict=quarantine`, which holds those rows back and lets the run continue.

## Gotchas
- A field whose values all look unique is still not the key unless it is flagged. The server rejects it with UNDECLARED_KEY, and an undeclared order field with UNDECLARED_ORDER.
- Held-back rows are still there. Do not call them deleted or fixed.

## Example
Facts not shown are ordinary.
```json
{
  "given": {
    "row_count": 900, "duplicate_event_rows": 40, "conflicting_event_rows": 3,
    "columns": [
      {"alias": "c1", "logical_type": "identifier", "distinct_count": 857, "is_event_id": true},
      {"alias": "c2", "logical_type": "identifier", "distinct_count": 900},
      {"alias": "c3", "logical_type": "category", "distinct_count": 4}
    ]
  },
  "settings": {"deduplicate": {"key": "c1", "order_by": null, "on_conflict": "quarantine"}},
  "decisions": [["PLAN-020", "deduplicate"], ["PLAN-022", "deduplicate"], ["PLAN-023", "deduplicate"]]
}
```
The second field has more distinct values, but nobody declared it, so it is not the key.
