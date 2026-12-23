# Operator guide

For the person who runs DataFlowAI. Analysts should start with the [walkthrough](../customer/walkthrough.md).

## Before you start

- Docker with at least 8 GB of memory and 20 GB of disk, and Python 3. Both figures are cautious choices, not measured minimums.
- **Memory:** the limits in `infra/compose/compose.yml` add up to about 13 GB. They are ceilings, which the services do not all reach at once. The largest are the worker with 3.8 GB, the scanner with 2 GB, the trainer with 1.8 GB and `tools` with 1.5 GB. With less memory than the sum, Docker can stop a stage under heavy load; it is then tried again.
- **Disk:** Docker lists the images built here at about 6.3 GB together. The largest is the trainer with 3 GB, which is the worker plus PyTorch for processors only. The databases, the malware scanner and Temporal are further images. Building needs further space for Docker's cache, and your data comes on top.
- `python scripts/luna.py up` creates `infra/compose/.env` with random local secrets, builds the images, applies migrations and waits until every service is healthy. A newer version adds the secrets it needs and never changes the ones that are there. Keep a copy of this file, apart from the backups.
- While nobody has an account, `up` also prints a one-time link for the first admin. `python scripts/luna.py link` prints a new one.
- Only the web port is published, on loopback. People sign in with an email and a password. For invitations, roles and your organization's identity provider, see [set up sign-in](sign-in.md).

| Service | Job | If it stops |
|---|---|---|
| `web` | Serves the workspace, forwards `/api` | The page is unreachable. Runs continue. |
| `api` | Sessions, uploads, runs, events, downloads | The page shows "reconnecting". Runs continue. |
| `dispatcher` | Delivers start and command requests to Temporal; reconciles | New runs stay pending until it returns. |
| `orchestrator` | Coordinates runs and records their state | Runs pause, then continue where they were. |
| `worker` | Inspection, cleaning, planning, exploring | The same. |
| `trainer` | Training, export, segments. The only image with PyTorch | Training stages wait. Other stages continue. |
| `connector` | Reads customers' databases, buckets and web addresses | Tests and imports wait, then fail with a reason. Everything else continues. |
| `memory` | Makes and searches the vectors of Luna's memory | Runs continue. Luna recognizes only files with exactly the same layout as before, and search compares words, not meaning. |
| `agent` | Talks with the language model an admin connected | Answers being written are marked interrupted within half a minute, and people can ask again. Runs continue. |
| `tools` | Looks up data and results for Luna | Luna says that a step did not work. Runs continue. |
| `postgres`, `storage`, `temporal` | Records, files, orchestration history | The API returns errors marked retryable. |
| `scanner` | ClamAV | Uploads are refused after five attempts. |

Sign in as a developer or admin and open **System** to see whether each part works, what waits in line, and why attempts failed. [Watch the system](#watch-the-system) explains the page.
The **Audit log** has its own page, which reviewers can open too.

### Open the database

Some procedures below need SQL. This opens PostgreSQL in the running stack:

```
docker compose -p luna-agent --env-file infra/compose/.env -f infra/compose/compose.yml exec postgres psql -U luna -d luna
```

If you chose another stack with `LUNA_PROJECT`, write that name instead of `luna-agent`, here and in every `docker compose` command below. Otherwise you change the wrong stack.

## Procedures

Each one lists how you notice, what is safe to do, how to confirm, and who to call. Replace the escalation names with your own before a pilot.

### Someone cannot sign in

For email accounts. With an identity provider, see [when sign-in stops](sign-in.md#when-sign-in-stops).

- **Notice:** the person reports it. The page gives the same answer for a wrong password, an unknown email, an account that is turned off and a pause after several wrong tries, so that nobody can find out who has an account.
- **Do:** after several wrong tries, wait; the pause is at most 15 minutes. For a forgotten password, an admin opens **People** and chooses **New password link**. If no admin can sign in, run `python scripts/luna.py password EMAIL`. If the account is turned off, an admin chooses **Turn on**.
- **Confirm:** the person signs in with the new password.
- **Escalate:** security owner, if someone reports attempts they did not make.

### Someone leaves

- **Do:** an admin opens **People** and chooses **Turn off**. Their sessions end at once, and automatic runs they set up pause at the next start. A colleague chooses **Resume** on those that should go on; they then run with the colleague's permissions. With an identity provider, take away the group there first and follow [decide who may enter](sign-in.md#2-decide-who-may-enter). If the person was the only admin, make someone else an admin first.
- **Confirm:** the People page shows the account as turned off.
- **Escalate:** security owner, if they knew passwords of connected databases or the provider's API key.

### A review is stuck

- **Notice:** the run shows "Waiting for review"; **System** counts the runs waiting for a person.
- **Do:** ask a reviewer or an admin to open the run and decide. Reviews expire after 72 hours, unless an admin chose another time under **Settings**, in the organization's rules. Expiry ends only the stages that depended on it.
- **Confirm:** the banner disappears and later stages start or are marked skipped.
- **Escalate:** the data owner, if no reviewer or admin is available.

### A worker is lost

- **Notice:** System shows a kind of work with "No worker", or a run's timeline shows more than one attempt.
- **Do:** `python scripts/luna.py up` restarts anything missing. Do not restart the run. Temporal notices a silent worker after 15 seconds and retries the stage.
- **Confirm:** the stage's attempts show "lost" then "committed", or "committed" then "recovered". Each stage has one set of outputs either way.
- **Escalate:** platform owner, if a stage uses all five attempts.

### The same file keeps failing inspection

- **Notice:** the dataset is marked rejected, with a reason.
- **Do:** read the reason. Structural problems need a corrected file. "Scanner could not check this file" means the scanner is down: check `python scripts/luna.py status`, then upload again.
- **Confirm:** a new version of the dataset is marked ready.
- **Escalate:** security owner, if the scanner flags a file.

### Orchestration history is lost or restored to an earlier point

- **Notice:** runs stay "running" with no active stage.
- **Do:** nothing for the first few minutes. The dispatcher asks Temporal about every open run each minute, and closes any run whose history is gone as failed, with a reason. The same check refuses files stuck in inspection.
- **Confirm:** the runs show failed. Start them again; their datasets are unaffected.
- **Escalate:** platform owner, to restore from a [backup](#back-up-and-restore) if history was lost.

### Storage is filling up

- **Notice:** uploads are refused for quota, or System shows little free disk. The alert rule "The disk is nearly full" warns earlier; it covers the disk that holds files, not other disks of the host.
- **Do:** delete datasets that are no longer needed from the project page. This removes the source file, everything derived from it, its library entries and its column names. Workflows someone saved from a run are separate documents and keep the settings in them. To change a quota, [in the database](#open-the-database): `UPDATE tenants SET quota_bytes = … WHERE slug = '…'`.
- **Confirm:** the deletion receipt shows zero remaining objects.
- **Escalate:** platform owner, to add capacity.

### A part is not working

- **Notice:** System names the part, or the alert "A part is not working" opens. If System says the dispatcher stopped reporting, treat the other figures as old.
- **Do:** `python scripts/luna.py status`, then `python scripts/luna.py up`, which restarts anything missing. Read the log of that service for the reason.
- **Confirm:** the part shows "Working" within a minute. Alerts about it close by themselves. Waiting work continues.
- **Escalate:** platform owner.

### Virus signatures are old

- **Notice:** System shows the date the scanner's signatures were published, and the alert "Virus signatures are old" opens. In the local stack they are as old as the pinned image, because it has no route to the internet.
- **Do:** update the scanner image, or give the scanner a signature mirror.
- **Confirm:** the date on System is recent.
- **Escalate:** security owner.

### Someone reports an error

- **Notice:** they quote the reference shown under the error message, 32 letters and digits.
- **Do:** search the logs for it: `docker compose -p luna-agent logs | grep REFERENCE`. The web server and the API write it on their lines. If the request started work, the dispatcher's `delivered` line has it too, with the ID of the run or file as `key`; search for that ID to follow the work through the workers. With tracing on, the reference is also the trace ID.
- **Confirm:** the lines name the route, the status and an error code. They never hold what the person typed or uploaded.
- **Escalate:** support, with the reference and the lines.

### Memories are not searched, or not removed outside

- **Notice:** the Memory page says that the memory service is not running or its language model did not load, that the chosen store does not answer, or that deleted memories are not yet removed.
- **Do:** `python scripts/luna.py logs memory`. If the service is down, start it with `python scripts/luna.py up`; nothing is lost. If it runs and the log says `embedder_missing`, the model files are missing from the image or damaged: build or pull the image again. If Qdrant or Pinecone refuses the key, an admin enters a new one under Settings, Memory. Deletions are tried again on their own, at most five minutes apart.
- **Confirm:** the store shows "In use and up to date".
- **Escalate:** security owner, if a store is gone for good while it still holds vectors. "Stop trying" records what may be left there.

### Choose where memories may be searched

The built-in search needs nothing. For Qdrant or Pinecone, `LUNA_CONNECTOR_ALLOW` in the environment sets the most an admin may approve: `*` for any server, a list such as `qdrant.example.com:6333`, or empty to allow none. Keys of outside stores are encrypted with `LUNA_CONNECTION_KEYS` from `infra/compose/.env`. For a Qdrant on this computer, use `http://host.docker.internal:6333`. An address without encryption is accepted only on a private network. **Neither has been tried against the real service:** the tests use small stand-in servers. Test yours with a few memories first.

### Back up and restore

A backup holds customer data. Keep it encrypted and as restricted as the stack itself.

- **Back up:** `python scripts/backup.py create DIR`. The services that write stop while it copies the database, files and orchestration history, so the three agree. Uploads, runs and answers pause until it finishes.
- **Before any restore:** `python scripts/backup.py ledger FILE` saves the list of deleted datasets, connections, imports and automatic runs, of withdrawn servers and tokens, of changes to people's accounts, and of what an admin removed, replaced or switched off: the language model, memory stores, memory itself, plugins and skills. Take it from the newest stack you still have, and keep a copy outside the backups.
- **Restore:** choose an empty stack with `LUNA_PROJECT` and `LUNA_PORT`, then `python scripts/backup.py restore DIR --deletions FILE`. Files are checked against the backup's checksums first, and what was deleted or withdrawn since the backup is taken away again before anyone can use it.
- **The connection key:** passwords of connections are in the backup only in encrypted form. They open only with `LUNA_CONNECTION_KEYS` from `infra/compose/.env`, which is not in the backup. Keep it somewhere else, never beside the backups. If it is lost, an admin must enter every connection's password again.
- **The model key:** the API key of the language model is encrypted too, with `LUNA_SEAL_KEY` from the same file. Keep it with the connection key. If it is lost, an admin enters the API key again.
- **What an admin set up:** with the list, a language model, memory store, plugin or skill that was removed since the backup is removed again, and one that was last switched off is off. A key that was replaced is taken out, so an admin enters the current one again; the language model then also needs **Test** and **Switch on for everyone**. What was switched on since the backup stays as it was in the backup. A skill or plugin that was changed since comes back in its earlier version: look through both pages before you switch anything on.
- **People:** after a restore everyone signs in again, and one-time links that were still open no longer work. With the list of deletions, accounts turned off since the backup stay off, and roles and permissions are as an admin last set them. Someone who chose a new password since the backup needs a **New password link**, because neither password works; for an admin, run `python scripts/luna.py password EMAIL` with the same `LUNA_PROJECT` and `LUNA_PORT`. People who joined after the backup must be invited again.
- **Without the list,** or with one written by an earlier version, accounts, roles and passwords are as they were in the backup. The language model, memory stores, plugins and skills are as in the backup too, keys included. Have an admin compare **People**, **Settings**, **Plugins** and **Skills** with today's before anyone else gets the address.
- **If the restore names an organization without an admin,** its admins were turned off or given another role, and their successor joined after the backup. Choose a person and run this [in the restored stack's database](#open-the-database): `UPDATE memberships SET role = 'admin', disabled_at = NULL WHERE user_id = (SELECT id FROM users WHERE subject = '<email>')`. Then create a password link for them as above.
- **Memberships removed in the database,** such as those of a customer who left, are not on the list. Remove them again.
- **Automatic runs** start again as soon as the restored stack is up. If the original still runs too, pause them in one of the two, or both will read the same sources.
- **Memories:** a single memory, conversation or dashboard that someone deleted after the backup comes back with it; they are not on the list. A Qdrant or Pinecone store that an admin had stopped using is emptied again by the memory service. If one is still in use, go back to the built-in search and choose the store again, which fills it afresh. When you restore a second copy only to test it, set `LUNA_CONNECTOR_ALLOW` to empty first, so that it does not change the store that the live copy uses.
- **Confirm:** sign in, open a finished run, and download its model. Its checksum must match the one recorded with the run.
- **Escalate:** platform owner.

### Rotate credentials

- **Do:** [in the database](#open-the-database) run `ALTER USER luna PASSWORD '…'`. Then stop the stack with `python scripts/luna.py down`, put the new values in `infra/compose/.env`, and start again with `up`. Changing `LUNA_SIGNING_KEY` cancels every outstanding upload and download link. To end every session at once: `DELETE FROM sessions`.
- **Connection passwords**, and the keys of Qdrant and Pinecone, use their own key; see [change the encryption key](connections.md#change-the-encryption-key). The language model's key uses another; see [limits, and the key](#limits-and-the-key).
- **People's passwords** are not in any file. Each person chooses their own; see [someone cannot sign in](#someone-cannot-sign-in).
- **Confirm:** all services are healthy and an old link returns "This link is not valid".
- **Escalate:** security owner, if a credential may have leaked.

### Luna does not answer

- **Notice:** the page Ask Luna says why. System lists `agent` or `tools` without a live worker.
- **Do:** follow what the page says. If the service is not running, `python scripts/luna.py up` starts it. If the provider refuses or cannot be reached, an admin opens **Settings**, **Model** and chooses **Test**, which shows the provider's own words.
- **Confirm:** the test passes, and a question is answered.
- **Escalate:** the owner of the provider account, for refused keys or used-up credit.

### A customer leaves

- **Do, as an admin of that organization:** pause its automatic runs and wait for active runs to end. Under **Settings**, go back to the built-in memory search if Qdrant or Pinecone was used, and wait until the Memory page shows nothing left to remove. Remove the language model, which deletes its key. Delete the connections, which removes their passwords. Delete each dataset version and keep the receipts. Delete saved workflows that name the customer's columns, and notes in Memory. Withdraw open invitations.
- **Do, last:** with an identity provider, take the tenant out of the sign-in rules first, or people regain access at their next sign-in. Then remove its memberships [in the database](#open-the-database), which ends its sessions: `DELETE FROM memberships WHERE tenant_id = (SELECT id FROM tenants WHERE slug = '…')`. This is also the only way to remove the last admin. To delete the conversations with Luna, which are otherwise kept: `DELETE FROM conversations WHERE tenant_id = (SELECT id FROM tenants WHERE slug = '…')`. Audit records stay for the agreed period.
- **Confirm:** no object remains under `t/<tenant id>/`, and every deletion is marked completed.
- **Escalate:** data owner, for the retention period and backups.

### An upgrade fails

- **Notice:** `migrate` exits with an error, or a service does not become healthy.
- **Do:** migrations run in a transaction, so a failed one leaves the schema as it was. Start the previous version again. Before promoting any workflow change, run `uv run pytest tests/replay`, which replays saved histories against the new code.
- **Confirm:** a run that was active before the upgrade finishes.
- **Escalate:** release owner.

## File limits

They apply to the unpacked table, whatever the file format, and are set in `packages/luna_domain/contracts.py` unless noted.

| Limit | Value | What the person sees |
|---|---|---|
| Uploaded file | 100 MB | Refused before sending |
| Unpacked data | 1 GB, and 200 times the packed size once past 16 MB (`unpack.py`) | "too large once it is unpacked" or "unpacks to more than 200 times its size" |
| Rows, columns, characters in a cell | 2,000,000, 500, 32,768 | The file is refused; a row with a longer cell is set aside |
| Inspection at upload | 180 seconds, 768 MB (`luna_activities/intake.py`) | "did not finish" or "needed more than its memory limit" |
| Older `.xls` workbook | 8,000,000 cells, counted from the first to the last filled cell of every sheet (`biff.py`) | "too large to open, or its filled cells are too far apart" |
| Workbook, Parquet or other binary table inside a zip | 100 MB unpacked (`unpack.py`) | "too large once it is unpacked" |

A large workbook is the slowest case. A 63 MB `.xlsx` with 5 million cells took about a minute to inspect on a busy laptop. Parquet or CSV is much faster.

## Privacy rules built into the software

Temporal history holds opaque IDs, stage kinds and status codes. Logs hold event names, IDs and exception types, never exception text. Column names, cell values and filenames are kept in PostgreSQL and object storage, not in history or logs. `tests/e2e/test_security.py` searches history, logs and events for planted values.

A language model is the exception to staying inside. Once an admin switches one on, Ask Luna sends it people's questions, file names, column names and types, and figures about groups that are large enough to show. It never sends rows. The **Model** part of **Settings** has the full list; see [connect a language model](#connect-a-language-model-for-luna).

## Connect a language model for Luna

Only an admin can do this, on the **Settings** page under **Model**. Until then Ask Luna answers nothing and sends nothing.

1. Choose the provider. Anthropic, OpenAI and Google have fixed addresses. For Azure, enter the address of your resource. For anything else that speaks the OpenAI format, enter its address.
2. Enter the API key. It is encrypted with `LUNA_SEAL_KEY` and cannot be read again on any page.
3. Choose **Find models** and pick one from the provider's list. There is no preselected model.
4. Choose **Save and test**. The test makes a real call and checks that the model can use tools. A model that cannot is not accepted.
5. Choose **Switch on for everyone**.

A provider on the internet also needs the rule **Use an outside planning model**, under **Change name and rules** on the same page. The page lists what is sent and what never is. Category names, such as a region, are sent only if you tick that box; otherwise the model sees a stand-in such as `value_3`.

### A model on this computer, with Ollama

Ollama normally listens only to programs on the same computer. Containers reach it at another address.

- **Windows and macOS with Docker Desktop:** start Ollama as usual. Use the address `http://host.docker.internal:11434/v1` and tick the approval for a private network.
- **Linux:** set `OLLAMA_HOST=172.17.0.1:11434` for the Ollama service, which is Docker's own network and not reachable from outside. Then use the same address as above.
- Set `OLLAMA_CONTEXT_LENGTH=16384`. Ollama's usual context is too short for Luna's instructions, the list of tools and a conversation, and it drops the beginning without saying so.
- Choose thinking **Off** for a small model on an ordinary computer. Answers come much sooner.

### What has been tested

The repository has no test that calls Anthropic, OpenAI, Google or Azure. Its tests of answers need a model you supply with `LUNA_E2E_MODEL_ADDRESS` and `LUNA_E2E_MODEL`, and are skipped without one. The Ollama steps above are not covered by a test either. Ask a few questions whose answers you know before you open Luna to others.

### Limits, and the key

- **Questions for each person, per day** and **Tokens for the organization, per month** stop new questions, and an answer that is being written, when they are used up. Every call to the model is recorded in `model_usage`.
- `LUNA_SEAL_KEY` holds one or more keys of 64 hexadecimal characters, separated by commas. To replace it, put the new key first and run `python scripts/luna.py up`. Then run `docker compose -p luna-agent --env-file infra/compose/.env -f infra/compose/compose.yml exec api python -m luna_platform.modelkey rotate`, remove the old key and run `up` again. Keep the old key as long as you keep backups made with it. If the key is lost, an admin enters the API key again.

## Turn on a hosted planning model

By default Luna plans runs with built-in rules, and nothing is sent anywhere. A language model can plan them instead. This needs a decision by the security owner, because it sends data-derived facts to a provider.

- **What the provider receives:** aliases such as `c4`, types, percentages and counts, the text of the skills your organization has switched on, and short facts from Luna's memory with the same aliases. Every request is searched for real column names and the filename, and blocked if any appear.
- **The simple way:** connect a model as described [above](#connect-a-language-model-for-luna) and tick **Also use it to plan new runs**. A provider on the internet also needs the rule **Use an outside planning model**.
- **The older way,** used only for runs that no connected model plans: switch on the same rule, set `LUNA_PLANNER_MODEL` and the provider's key for the `worker` service, and give that container a route to the provider. The local stack has none on purpose.

If the provider fails, times out or proposes something invalid, the local rules plan the run and the plan shows why. **No request to a real provider has been tested.**

## Watch the system

Three places show what is going on, from the plainest to the most detailed.

**A run's timeline** (open a run, then Timeline) is for everyone who can see the run. It shows how long each step waited and worked, each attempt, and what happened after a failure. It comes from DataFlowAI's own records and stays as long as the run does.

**System** is for developers and admins.

- The dispatcher measures the database, file storage, Temporal, the scanner and each group of workers, the connector and Luna's memory, agent and tools services included, every 20 seconds, so the figures exist even when nobody looks. A figure that cannot be read says so.
- Parts, disk, waiting work and workers are for the whole installation. Failures, durations, files and planning requests to a language model are for the organization you signed in to. Tokens used by questions are under Settings, Model.
- `/operations`, the page's earlier address, still leads there.

**Temporal's own dashboard**, at `/temporal/`, shows every event of every workflow.

- It opens for developers and admins of the organization that runs the installation, which is the first one created. It lists the workflows of all organizations, so others are refused. It shows IDs, stage kinds and status codes, not data.
- It is for looking only. The web server passes on nothing but reads, so nobody can stop a workflow around DataFlowAI's permissions and audit log.
- Temporal forgets finished runs after its retention period. System shows how long that is.
- `LUNA_TEMPORAL_UI=off` in `infra/compose/.env` closes it. The container's own port is never published.

### Alerts

An admin turns rules on under **System, Set up alerts**. All are off at first.

| Rule | Opens when | Who can use it |
|---|---|---|
| Work is stuck | a run, file check, import or hand-over has not moved for this many minutes | every organization |
| The same failure keeps happening | attempts failed for one reason this many times in 24 hours | every organization |
| A part is not working | a part has not answered for this many minutes | the organization that runs the installation |
| The disk is nearly full | less than this percentage is free | the same |
| Virus signatures are old | the newest signatures are older than this many days | the same |

Open alerts appear on System and as a number beside it in the menu. They close by themselves once the cause is gone, and closed ones are kept for 90 days. DataFlowAI does not send them anywhere yet. The dispatcher checks the rules, so if the dispatcher or the database is down no alert can open: watch those two from outside as well, for example with `infra/observability/alerts.yml`.

### Traces and metrics

Nothing leaves the installation unless you set an address. Set `LUNA_OTEL_URL` to an OpenTelemetry collector's HTTP address, such as `http://collector:4318`, and every service sends:

- **Traces** of requests, hand-overs, activities, isolated jobs and model calls. A run's trace ID is the run's ID without dashes. A request's trace ID is the reference people see on an error.
- **Metrics** about the same, plus the state of each part, free disk and the age of the signatures, and the Temporal SDK's worker metrics.

Only a fixed list of attributes can be recorded, each with a fixed form: IDs, codes, counts and times. File names, column names, values, email addresses and prompts have no place in it, and `tests/unit/test_observability.py` checks that they are dropped.

`LUNA_OTEL_METRICS_URL` still sends the Temporal worker metrics alone, over gRPC. `infra/observability/` has a sample collector, which only prints what it receives, and sample alert rules.
