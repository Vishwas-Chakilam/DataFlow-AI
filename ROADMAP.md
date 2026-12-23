# Roadmap

What DataFlowAI could do next, in the order we would build it. Nothing on this page exists yet, and nothing here is a promise with a date. What works today is in the [README](README.md); what was tested, and what was not, is in the [verification record](docs/verification.md).

**Size:** S is one clear change. M touches several parts. L needs a design first.
Want to work on something? Open an [issue](https://github.com/Vishwas-Chakilam/DataFlow-AI/issues/new/choose) and name the item. Items marked 🌱 are good to begin with.

## 1. Prove what is built

These need little new code. They remove the largest unknowns, so they come first.

- [ ] **Try real language models** (M). Ask Luna questions whose answers are known, with at least one hosted model and one local model. *Done when:* a published table shows how many answers were right, wrong or refused for each model.
- [ ] **Try Qdrant and Pinecone with real accounts** (S) 🌱. *Done when:* saving, searching, deleting and moving back to the built-in store pass on both.
- [ ] **Test SQL Server and switch it on** (S) 🌱. The reader exists, but is not offered. *Done when:* it passes the same tests as the other databases.
- [ ] **Measure load** (M). *Done when:* the documents say how many people and which file sizes one server of a given size can carry.
- [ ] **Compare predictions with what really happened** (M). *Done when:* a second period with known outcomes confirms, or corrects, the stated quality of a model.

## 2. Make each result easier to use

- [ ] **A one-page brief for every run** (S). What changed, why it matters, what to do next. Every sentence links to its evidence.
- [ ] **Predict inside the app** (M). Upload new records, get them back with a prediction and the main reasons. Today you download the model and run it yourself.
- [ ] **Alerts outside the app** (M). Email, Microsoft Teams or Slack, when a run ends, a figure crosses a limit, or data does not arrive. Messages carry a link and no customer data.
- [ ] **Your own business terms** (M). Define “active customer” or “late payment” once. Findings, dashboards and Luna then use the same definition, with its version.
- [ ] **Exceptions with an owner** (M). Assign a held-back record or a finding to a person, with a note and a state.
- [ ] **Reports as PowerPoint and Word files** (S) 🌱. Today a report can be printed or saved as PDF.

## 3. Look after models over time

- [ ] **Model health** (M). Compare new data with the data a model learned from, and say in plain words when it should be trained again.
- [ ] **What if?** (M). Change a value and see how the prediction moves, with a clear note that this shows what the model expects and does not prove a cause.
- [ ] **Train again on a schedule** (M). A new model takes over only if it beats the present one on the same records, and only after a person agrees.
- [ ] **Predictions for other systems** (L). An address that other programs can call, with its own keys, limits and log.

## 4. Reach more data

- [ ] **Data warehouses** (M each): Snowflake, BigQuery, Databricks, Amazon Redshift.
- [ ] **Shared folders** (M each): SharePoint and OneDrive, Google Drive.
- [ ] **Oracle databases** (M).
- [ ] **OpenDocument spreadsheets** (S) 🌱.
- [ ] **Business systems** (L): a described way for others to add a connector, with tests they can run themselves.

## 5. Ready for a large organization

Before real customer data goes in, read this part first: the first three items also stand as open points in the verification record.

- [ ] **A sandbox of its own for each file job** (L), with a separate system user and kernel boundary.
- [ ] **Separate database accounts** (M) for the web service, the agent, the tools and the workers, plus row-level security as a second barrier between organizations.
- [ ] **An independent penetration test** (L), with its findings closed.
- [ ] **Run on Kubernetes** (L), with a Helm chart, managed PostgreSQL and storage, and an external secret store.
- [ ] **More than one server** (L), so that one can fail without stopping the work.
- [ ] **Accounts from the company directory** (M). People who join or leave are added or removed automatically (SCIM).
- [ ] **Retention rules** (M). Each organization decides how long files, results and memories are kept.
- [ ] **More languages** (M). All texts of the screen in one place, then the first translation.

## 6. A project others can join

- [ ] **Numbered releases** (S), with a change log and ready-made images, so that nobody has to build them.
- [ ] **A place for shared skills and plugins** (L), each checked and signed before it can be installed.
- [ ] **A public demo** (M) with invented data that is reset every day.
- [ ] **Repair the automatic Python updates** (S) 🌱. Dependabot stops with an error on `uv.lock`; the npm and GitHub Actions updates work.

## Known limits to remove

- [ ] A person who asks many questions can sometimes work out a small group's figure by subtracting one answer from another (L).
- [ ] When clocks go back, the page can show the next daily automatic run one hour early in some time zones (S) 🌱.
- [ ] After a restore, single memories, conversations and dashboards that were deleted since the backup are there again (M).

## What we do not plan

- Free SQL written by the language model against your database.
- Sending rows of your data to a language model.
- Models that act on their own in other systems without a person's agreement.
