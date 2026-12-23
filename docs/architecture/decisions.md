# Decisions

Each entry records what was chosen, why, and what would reopen it.

## 1. Google ADK runs the planner, inside a Temporal activity

Luna's planner is one ADK `LlmAgent` with five typed tools: `observe_dataset`, `list_stages`, `load_skill`, `check_plan` and `submit_plan`. Only the model behind it changes. The default is `LunaRulesModel`, a local, deterministic subclass of ADK's `BaseLlm`: no key, no network. A hosted model uses the same tools, callbacks and checks, and is off unless both the deployment and the tenant's policy enable it.

The planner has five built-in written skills: grain and duplicates, missing values, prediction readiness, descriptive exploration, and replanning after cleaning. Each is a `SKILL.md` file in `packages/luna_agent/skills/`, read through ADK's own skill mechanism; scripts are never offered. An organization can add its own (decision 16). The run's recorded steps name every skill loaded. Skills are advice: each plan still has to pass the same compiler and policy checks, and the local planner follows its coded rules whatever a skill says. Tests fail if a skill names a rule, stage or setting that does not exist. No hosted model has been tried with them.

ADK runs in an activity because its behaviour is not replay-safe. Workflow code sees only the resulting stage IDs. ADK 2.x's own documentation disagrees about overriding `BaseAgent._run_async_impl`, so we do not subclass `BaseAgent`.

`google-adk` is pinned to exactly 2.17.1, because our checks that prompts never reach telemetry were made against that version. *Reopen when upgrading ADK: rerun `tests/unit/agent`.*

## 2. One compiler for every plan

`luna_domain.graph.compile_graph` is used by the planner's tools, the builder's validate and publish calls, run creation, and again before each stage executes. The workflow interprets whatever graph is pinned to the run; it has no fixed stage list.

## 3. Data code runs in a separate process without credentials

Each stage is a function that receives files and parameters and writes files. It runs in a child process with a minimal environment, CPU, file-size and descriptor limits, a watched memory ceiling and a deadline. The worker containers sit on an internal network with no route out; only the memory service has one (decision 11).

*Known limit:* the child runs as the same operating-system user as its worker, so a parser exploit could read the worker's environment. For untrusted customer files in production, run each job in its own sandbox (a Kubernetes job with gVisor, or equivalent). This is an open production gate.

## 4. One committed result per operation

The operation key is a hash of tenant, run, node, input digests, parameters, contracts and recipe version. An attempt reserves the key, writes blobs to a location only it uses, reads them back to verify, then commits manifest, artifacts, receipt, state and event in one PostgreSQL transaction, fenced by its attempt token. A retry finds the committed receipt and returns it. A reservation left by a dead worker is taken over by the next attempt; its unreferenced blobs are swept after two hours.

## 5. Models are downloaded as pickle files, on purpose and under rules

People asked for a file they can load in Python with two lines, and only a pickle does that for every model, neural networks included. An earlier version shipped ONNX only. A pickle runs code when it is opened, so these rules apply:

- DataFlowAI opens a pickle in one place: `luna_models/verify_runner.py`, a separate process with networking disabled, inside the training container. It opens only the file that the same job has just written.
- Uploaded files and stored downloads are never unpickled. Stages pass data to each other in formats that hold no code.
- The verification must reproduce the reference predictions through the shipped `predict.py` path. Otherwise that model has no download; the other models keep theirs.
- `model.pkl` holds classes from the small `dataflow_model` package, scikit-learn, NumPy and pandas only. Neural networks are trained with PyTorch and shipped as plain arrays, so using one does not need PyTorch.
- `predict.py` compares the file with the SHA-256 in `manifest.json` before opening it. That finds damage, not a forger: whoever can replace the model can replace the manifest. The README and the screen say to open only files from people you trust.

A portable `model.onnx`, which holds no code, is added when it reproduces the same answers in an environment with just NumPy and ONNX Runtime. When it does not, the download says so and has the pickle alone.

Training and downloads use the same field-parsing file (`dataflow_model/fields.py`), so a raw value cannot mean one thing in training and another in use. A model that answers by looking up past records contains them. Its download is restricted to people who may see row-level data.

## 6. Ambiguity is recorded, not resolved

A date such as 03/04/2025 stays flagged unless the data contract declares its order. Records that share an event ID but disagree are all held back; none is picked as correct. Identical rows without a declared event ID are counted, not merged, because both may be real.

## 7. Uploads and downloads go through the API

Presigned storage links cannot be revoked at once. Proxying means a revoked session, a changed policy or a deleted dataset takes effect on the next request.

## 8. SeaweedFS as the local object store

MinIO's public images can no longer be pulled anonymously. SeaweedFS speaks enough S3 for local use. A customer deployment uses versioned object storage of the customer's choice.

## 9. ClamAV signatures ship in the image

The local stack has no internet route, so signatures are as old as the pinned image. A customer deployment needs a signature mirror. If the scanner is down or unsure, files are refused.

## 10. Dependencies

Versions are locked with hashes in `uv.lock` and `package-lock.json`, and images are pinned by digest. Versions released in the last seven days would normally wait; ADK 2.17.1 was newer than that when chosen and was kept because it is the version we tested.

## 11. Every file format becomes the same text cells

All formats are read inside the supervised inspection job and turned into the text cells that later stages already use, so nothing after inspection knows the source format. The content decides what a file is. A name that disagrees is refused with the reason, with two exceptions: compressed text is unpacked whatever its name says, and JSON and JSON Lines are told apart by content.

- **Excel.** `.xlsx` is read by a small streaming parser (`workbook.py`) instead of a library. It keeps the stored digits, sees formulas that were never calculated, and holds only the shared text in memory. A document type declaration is refused, which rules out entity expansion. `.xls` is read by `python-calamine` (MIT) after `biff.py` checks for passwords, error cells and far-apart cells, because calamine allocates the whole rectangle between them.
- **Sheet and header.** The first visible sheet with a header, one data row and at least two columns is used; a sheet with a single column is used only when there is no other, because lines of text on a cover sheet look the same. Rows with a single cell in the first column are skipped as titles when a wider row follows. Anything else above the header is refused, not guessed. The inspection record names the sheet used and the others. Choosing a sheet is not offered: plans are checked against the columns found at upload, so it needs a choice at upload time.
- **ORC and Zstandard.** `pyorc` (Apache-2.0) and `backports.zstd` (PSF-2.0) were chosen over `pyarrow`, which is about 60 MB and changes how pandas stores text during training. Arrow, Avro and Parquet use Polars.
- **Nested values.** One level of an object becomes `outer.inner` columns; lists and deeper values stay as JSON text. JSON Lines rows with nested values used to be set aside and are now kept. Binary, duration and mixed-type columns are refused.
- **Unpacking.** Compressed data is counted while it is read and stops at 1 GB or, past 16 MB, at 200 times the packed size. Arrow and Avro sizes are added up before decoding.

*Known limit:* Parquet and ORC decoders are bounded by the job's memory ceiling, not by a size check before decoding. *Reopen when customers need sheet choice or OpenDocument files.*

## 12. One service with a way out

Reading a customer's database needs a route out of the stack, and a route out is what an intruder would want most. So one service, the connector, has it. It holds no signing key, runs no code from files or models, and opens no port. The API only records what is wanted and never connects itself.

An address passes three checks: the installation's own limit (`LUNA_CONNECTOR_ALLOW`), an admin's approval of that host and port, and a refusal of loopback, link-local, cloud metadata and this stack's own networks that nobody can lift. The name is looked up once and the driver receives the checked address, so a name that changes its answer gains nothing. All three are repeated for every import.

*Known limit:* the connector still holds the database and storage credentials that every worker holds, because it writes the imported file itself.

## 13. People choose a table, not a query

Free SQL would make "read only" depend on the account alone. Choosing a table, columns and one growing column keeps every statement ours. PostgreSQL, MySQL and MariaDB also run in a read-only transaction. MongoDB has none, so there the account's rights are the only guard, and the form shows which rights to give.

An import becomes an ordinary dataset version. Scanning, inspection and every later stage are the same as for an upload.

## 14. Automatic runs decide in PostgreSQL

Temporal Schedules only knock. Whether a run follows is decided under a lock on the trigger's row, where the last run, new data, quotas and the owner's present role can be read together, and every outcome is recorded, including "nothing new". Missed or repeated knocks therefore do no harm.

## 15. Memory is a list of typed facts, not a transcript

After a run finishes, Luna saves what helps next time: the layout, declared contracts, checks that found problems, stages chosen, results against the baseline, changes since the last period and review decisions. Code picks these facts, not a model, and each one must fit a strict type in `luna_domain/memory.py`. There is no field that could hold a row, a cell value, a category label or a file name. Column names are kept, because a fact is about a column; the hosted planner sees them only as aliases, as before.

A saved fact is strengthened when a later run confirms it and replaced when a later run says otherwise. Each project and organization has a cap; the least confirmed and oldest go first, and what a person wrote goes last. Deleting a dataset deletes every memory learned from it.

Notes are the one free text. People write them, and the assistant can through `luna_platform.memory.remember`. They are refused when they contain an address, a long number or a value the writer has seen in the data. That check cannot recognize every name, so the page asks for none. Notes are shown to people and to the assistant; the planner does not read them.

When a run is planned, the few closest memories of the same organization are offered as evidence. The plan records which were offered and which were used. A memory can explain or order a choice. It cannot skip a check, declare a contract or grant a permission, because the same compiler and policy checks run afterwards.

**Embeddings are made on this installation** by all-MiniLM-L6-v2 (8-bit ONNX, 23 MB), fetched while the image is built from a fixed revision and refused unless its checksum matches. ONNX Runtime's official builds report usage to their maker by default; `ORT_DISABLE_TELEMETRY` turns that off here. A separate memory service holds the model once, instead of every worker, and answers questions through a PostgreSQL table.

**PostgreSQL holds the truth, whichever store searches.** By default the search is a cosine comparison over at most 2,000 vectors, so pgvector would add a different database image and no speed. An admin can choose Qdrant or Pinecone instead. That store receives only the vectors, random memory IDs and one random ID for the organization. Its answer is a list of candidates: each is looked up again in PostgreSQL with the organization's ID and scored there, so a wrong or stale answer cannot show another organization's memory. If the store does not answer, the built-in search is used and the page says so.

Vectors can give away roughly what a text is about, so an outside store counts as a transfer. The admin confirms the exact statement, and the audit log keeps it. The memory service has a route out for this. It has no signing key and no access to files, connects to the address it checked, follows no redirects and refuses private addresses that belong to this installation.

*Reopen when an organization needs more than 2,000 memories.*

## 16. An organization's skills are advice with the lowest authority

Skills use the open Agent Skills format, and one validator reads built-in and customer skills. Only an admin adds or changes them. A skill holds text: `scripts/` is refused, links are never opened, and `allowed-tools` is stored but grants nothing. ADK's skill tool offers them next to the built-in ones, marked as advice from the organization. Whatever a skill says, the plan passes the same compiler and policy checks.

Text only helps a model that reads text. With the built-in rules a skill has no effect, and the pages say so. With a hosted model the skill's text goes to that provider; a skill that contains a column name of the file is held back by the same guard as every other request.

## 17. A plugin is data, and no uploaded code runs

A plugin is one YAML or JSON file with a skill, preset options and an optional workflow. A safe loader reads it into a strict model, and an unknown field is refused. Presets can set only the options listed in `luna_domain/plugin_format.py`. Limits that protect people can only be made stricter, and policy still wins. The built-in rules obey presets, so a plugin works without a hosted model.

Running uploaded code needs more than this system has. Before that changes, it would need: a sandbox per execution with its own kernel boundary (gVisor or a small virtual machine); no network, credentials or shared disk; fixed limits on time, memory and output; input that the organization's policy allows that code to see; signed packages with a named publisher and a review before first use; and a way to stop one everywhere at once. The child process in decision 3 is not that sandbox.

## 18. Ask Luna: one service talks to the model, another touches the data

Two processes share the work, and PostgreSQL is the only link between them and the API.

- `agent` is the only service that reaches a language model, over its own network. (The connector and the memory service have ways out of their own, for decisions 12 and 15.) It holds no storage credentials and no data library, so it cannot open a file. It claims a question, runs one ADK `LlmAgent`, and appends numbered events that the API streams to the browser.
- `tools` runs what the agent asks for: reading results, answering questions on data, preparing proposals. It sits on the internal network only. Before every call it loads the person's session, role and grants again, so signing out or losing a role takes effect in the middle of an answer.

A request is a row with a lease. If a service dies, the lease expires, the answer is marked interrupted and the person can try again. Resuming a stream, stopping an answer and restarting a service all follow from the rows, and the API needs no route out. Temporal is not used here: an interrupted answer should be shown and retried by the person, not replayed.

*Known limit:* both services use the same database account as the API. A separate PostgreSQL role for `agent` is a production gate.

## 19. ADK's own model classes, no LiteLLM

ADK has native classes for Gemini, OpenAI-style and Anthropic models, and each accepts a prepared client. Every client uses our HTTP transport, which looks a name up once, checks each address, connects to the checked address and never follows a redirect. LiteLLM would add a large dependency and its own HTTP path around that check.

Whether a provider counts as external is decided by the address reached, not by its label. A public address needs `allow_external_provider` in the organization's policy and https. A private address, such as a model on the same computer, needs an admin's explicit approval instead.

## 20. What a model may see

Column names, file names, the person's own words and aggregates may be sent. Rows and cell values are not. Result views hold cell values in places that look aggregate: the most common values, group names, minimum and maximum, chart titles. Each tool result is therefore rebuilt from an allow list for the model, and a category is replaced by a stand-in such as `value_3`. The browser puts the real word back, as plain text.

An admin may allow category names to be sent. That applies only to columns not marked personal, sensitive, identifier or free text, and only for a person who has row-level access.

## 21. Questions on data are structured, never SQL

The model fills in a form: measures, groupings, filters, sort and limit. Our code compiles it to DuckDB with bound parameters, over a copy whose columns are renamed `c0`, `c1` and so on, so no text from a file or a model becomes part of a statement. It runs in the same limited child process as every stage. Groups below the policy's smallest group size are hidden, and a question matching fewer rows than that gets no figures.

A share or a count of gaps is left empty when it, or what remains, rests on fewer rows than that. Results of a run are held to the same limit before a model reads them; people still see the exact counts. The planner is different: its rules need the exact counts of repeated, conflicting and unusable rows, so the settings page lists them as sent when an admin lets the model plan.

*Known limit:* two questions that differ by one filter can reveal a small group by subtraction. Every question is recorded with its author.

## 22. Luna proposes, a person confirms

Tools that change something only store a proposal. The browser confirms it in a separate request with the digest of the exact stored arguments. It works once, only for the person it was made for, and their role is checked again. Deciding a review is never offered.

## 23. Luna's abilities are a registry

A tool is one entry: a name, a typed form, a plain description, the words shown while it runs, and a function. The agent loop only knows the registry, so an ability is added without changing the loop. A tool that starts work or changes something registers a proposal kind instead, and a person confirms it.

Memory is reached through one module with `remember` and `recall`. The installation's own memory is found by name; without it, or when an admin switched memory off, neither tool is offered to the model and nothing on the page mentions it. A saved memory is shown at once as “Luna will remember”, with an undo.

Only an admin sets up the language model. Everyone else uses what the admin set up.

## 24. A note is saved only when the person said it

Words in a file can tell a model to remember something. Before a note is saved, our code compares it with what the person wrote and with the answer they were replying to. Every number in the note, and a third of its longer words, must appear there. The note is then shown with an undo.

A note also never names a category from the data, even when an admin lets categories be sent: it lasts longer than that setting and other people read it. The words compared are those the conversation has seen or asked about and those the project's results show. Recall compares again with every word seen in the project, because a person can correct a note and settings change. With sending allowed and row-level access, only words from private columns are held back then.

*Known limits:* a category nobody has looked at yet is not known to be one. Everyday words such as “paid” or “open” and single letters are allowed.

## 25. Figures are checked after the answer

Each figure in an answer is looked up in the tool results and in the conversation, allowing for rounding, percentages and words such as million. What is not found is listed under the answer for the person to check. The answer is not changed or held back, because a sum Luna worked out itself can be right.

*Known limit:* a figure that exists in the results can still be used for the wrong thing. The links under each answer are there to check that.

## 26. What people see of a run comes from our records, not from Temporal

Temporal deletes the history of finished runs after its retention period, and reading it needs a call for each run. Each attempt is therefore recorded in PostgreSQL, with how long it waited, and the timeline is built from that. Temporal's own dashboard stays available for depth.

## 27. Temporal's dashboard sits behind our sign-in and only reads

The dashboard has no permissions of its own that fit ours. nginx asks the API before each request, passes on GET only and drops the session cookie, so terminating a workflow around our audit log is not possible. The dashboard lists every organization's workflows, so only the organization that runs the installation, the first one created, may open it. It is another program on our origin, so its content policy lets its scripts reach only `/temporal/`, never `/api/`.

## 28. Telemetry has a list of what it may say

Spans and metrics accept only listed attributes, each with a pattern. A filter that looks for private data would have to recognize it; a list does not. OpenTelemetry's global providers stay unset, so a library that traces itself, as ADK does, exports nothing.
