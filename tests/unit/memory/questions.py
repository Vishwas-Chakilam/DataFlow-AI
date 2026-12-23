"""Labelled synthetic questions and the memory that answers each. No real data."""

MEMORIES = {
    "blank discount": "In this data, a blank discount means zero. Otherwise averages come out too high.",
    "monthly totals": "The team prefers monthly totals over weekly ones. Reports go out once a month.",
    "test shops": "Leave out shops used for training staff. Their orders are not real sales.",
    "returns negative": "Returned goods are booked with a negative quantity. They must be added, not dropped.",
    "currency": "All amounts are before tax. The finance team compares them with the ledger.",
    "reopened": "A ticket that was reopened counts once. The first closing date is the one that matters.",
    "late payment": "“days late” almost gave away the outcome on its own, so it was left out of the model.",
    "gaps region": "“region” was missing more often than the limit allows. It affected 32% of rows.",
    "model better": "The model beat the baseline for “churned” (PR-AUC 0.61 against 0.22).",
    "day first": "Declared for this layout. Event ID: “invoice id”. “due date” is day first.",
    "sensor swap": "Sensors were replaced last summer, so earlier temperatures are not comparable.",
    "stages": "Stages used: Profile, Standardize, Deduplicate, Handle missing values, Explore, Publish.",
}
# Used to choose MEANING_THRESHOLD
QUESTIONS = {
    "what does an empty discount mean?": "blank discount",
    "how should I group sales over time?": "monthly totals",
    "are there stores we should ignore?": "test shops",
    "how are refunds recorded?": "returns negative",
    "do prices include VAT?": "currency",
    "which field leaked the target?": "late payment",
    "did the churn model work?": "model better",
    "can I compare old temperature readings?": "sensor swap",
}
# Judged once with the threshold already fixed
HELD_OUT_QUESTIONS = {
    "is no discount the same as nothing off?": "blank discount",
    "weekly or monthly reports?": "monthly totals",
    "how do we count tickets opened a second time?": "reopened",
    "which column has many missing values?": "gaps region",
    "how are dates written in the due date column?": "day first",
    "what steps did the last analysis run?": "stages",
    "why is quantity below zero?": "returns negative",
}
OFF_TOPIC = ["what is the weather in Paris tomorrow?", "write a poem about the sea", "who won the football match?", "how do I bake bread?"]
