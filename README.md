# DataFlowAI

[![CI](https://github.com/Vishwas-Chakilam/DataFlow-AI/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Vishwas-Chakilam/DataFlow-AI/actions/workflows/ci.yml)
[![Full app](https://github.com/Vishwas-Chakilam/DataFlow-AI/actions/workflows/full-app.yml/badge.svg?branch=main)](https://github.com/Vishwas-Chakilam/DataFlow-AI/actions/workflows/full-app.yml)
[![Security](https://github.com/Vishwas-Chakilam/DataFlow-AI/actions/workflows/security.yml/badge.svg?branch=main)](https://github.com/Vishwas-Chakilam/DataFlow-AI/actions/workflows/security.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**Turn a messy table into answers you can check, and a prediction model you can take away.**

You upload a file or connect a database. DataFlowAI checks it, plans the analysis, cleans the data, finds the patterns and, if you ask for predictions, trains and tests models. Every figure comes with the evidence behind it. The assistant that plans the work and answers questions is called **Luna**. Everything runs on your own servers, and everything is open source.

![A tour of DataFlowAI: from sign-up and upload to findings, a tested model and a dashboard](docs/images/tour.gif)

*Recorded in the running product with the sample invoices from this repository. The companies in them are invented.*

**Contents:** [What you get](#what-you-get) · [Start in three steps](#start-in-three-steps) · [Your first analysis](#your-first-analysis) · [Architecture](#architecture) · [How a run works](#how-a-run-works) · [How the agent is built](#how-the-agent-is-built) · [How memory works](#how-memory-works) · [Organization artifacts](#organization-artifacts) · [Models](#models) · [Security and privacy](#security-and-privacy) · [Observability](#observability) · [Test results and limits](#test-results-and-limits) · [For developers](#for-developers) · [Contribute](#contribute)

## What you get

| | |
|---|---|
| **Answers in plain words** | What the data is about, what changed, which patterns matter, and on how many records each statement rests |
| **Careful cleaning** | Repeats merged, conflicts held back for a person, unclear dates flagged and never guessed. The original file is never changed |
| **Tested models** | Several kinds of model compared on records they have never seen, against having no model at all. One that is not better is not released, unless your organization allows it |
| **Files you can take away** | Cleaned data, a report, and models that run on your own computer without a connection |
| **Dashboards** | Charts that are worked out again when new data arrives |
| **Automatic runs** | On a schedule, when data arrives, or when another system calls |
| **An assistant with a memory** | Luna answers questions about your data and remembers what it learned from earlier files |
| **Open source** | MIT license. Read it, change it, run it where you like |
| **Control** | Five roles, an audit log, reviews by a person, and a page that shows the state of every part |

<table>
<tr>
<td width="50%"><img src="docs/images/overview.png" alt="Overview of a finished run"><br><b>Overview.</b> The result first, then the details.</td>
<td width="50%"><img src="docs/images/findings.png" alt="Findings with charts"><br><b>Findings.</b> Every chart says what it is based on.</td>
</tr>
<tr>
<td><img src="docs/images/model.png" alt="Model comparison"><br><b>Model.</b> How good it is, and when not to use it. In this sample a missed late payer was set to cost three times as much as a false alarm, so the model is deliberately cautious: it finds 98 of 100 late payers and accepts more false alarms.</td>
<td><img src="docs/images/dashboard.png" alt="A dashboard"><br><b>Dashboard.</b> The charts you want to keep an eye on.</td>
</tr>
</table>

## Start in three steps

You need [Docker](https://www.docker.com/products/docker-desktop/) with at least 8 GB of memory and 20 GB of disk, Python 3, and Git.

**1. Get the code**

```
git clone https://github.com/Vishwas-Chakilam/DataFlow-AI.git
cd DataFlow-AI
```

**2. Start it**

```
python scripts/luna.py up
```

On macOS and Linux, write `python3` instead of `python`. The first start downloads and builds everything, so it takes a while. Later starts are much quicker. Passwords and keys for this installation are made for you and stay on your computer.

**3. Create your account**

When everything is ready, the command prints a link. Open it, name your organization, and choose an email and a password. You are the first admin. The link works once, for 24 hours; `python scripts/luna.py link` prints a new one while nobody has an account.

From then on the address is <http://localhost:7380>. Invite others under **People**.

![Creating an organization](docs/images/sign-up.png)

<details>
<summary><b>More commands and settings</b></summary>

| Command | Effect |
|---|---|
| `python scripts/luna.py link` | Print a new link for the first admin, while nobody has an account yet |
| `python scripts/luna.py organization` | Print a link that creates a further organization and its first admin |
| `python scripts/luna.py password EMAIL` | Print a link to choose a new password |
| `python scripts/luna.py status` | Show each service's health |
| `python scripts/luna.py logs worker` | Show recent logs |
| `python scripts/luna.py down` | Stop and keep the data |
| `python scripts/luna.py reset` | Stop and delete this stack's data |

Set `LUNA_PORT` to use another port. To sign in through your company's identity provider, see [sign-in](docs/operator/sign-in.md). The [operator guide](docs/operator/runbook.md) covers memory, disk, backups and upgrades.

</details>

## Your first analysis

Make the sample files with `uv run python tests/fixtures/generate.py` ([uv](https://docs.astral.sh/uv/) installs what it needs), or use a file of your own.

1. **Add data.** Create a project and drop in a file. It is scanned for malware and read.
2. **Choose what you want.** *Describe this data* needs no answers from you. *Set up a run* lets you say what to predict. *Build models* shows what your data can predict.
3. **Watch or walk away.** The plan shows every step and why Luna chose it. You can close the page.
4. **Read the results.** Overview, data quality, findings, model, downloads.
5. **Keep what matters.** Put a chart on a dashboard, save a file for your organization, or repeat the run next month and see what changed.

The [walkthrough](docs/customer/walkthrough.md) explains each screen, with the answers to give for the sample file.

## Architecture

```mermaid
flowchart TB
    person([People in a browser])
    other([Your other systems])

    subgraph stack["Your server"]
        web["<b>web</b><br/>React workspace"]
        api["<b>api</b><br/>FastAPI: accounts, uploads, results"]
        disp["<b>dispatcher</b><br/>hands over work reliably"]
        temporal["<b>Temporal</b><br/>keeps every run going"]
        orch["<b>orchestrator</b><br/>coordinates runs"]

        subgraph work["Workers: no way out to the internet"]
            worker["<b>worker</b><br/>inspect, plan, clean, explore"]
            trainer["<b>trainer</b><br/>train and verify models"]
            tools["<b>tools</b><br/>looks things up for Luna"]
            scanner["<b>scanner</b><br/>malware"]
        end

        subgraph out["Each with one guarded way out"]
            connector["<b>connector</b><br/>reads your databases"]
            agent["<b>agent</b><br/>talks to the language model"]
            memory["<b>memory</b><br/>embeddings and search"]
        end

        pg[("<b>PostgreSQL</b><br/>records, memories, audit log")]
        s3[("<b>Object storage</b><br/>files, results, models")]
    end

    dbs[("Your databases,<br/>buckets, web addresses")]
    llm["Language model<br/>(optional, you choose)"]
    vec[("Qdrant or Pinecone<br/>(optional)")]

    person --> web --> api
    other -->|token| web
    api --> pg & s3
    api --> scanner
    pg --> disp --> temporal
    temporal <--> orch
    temporal <--> worker & trainer & connector
    worker & trainer --> s3
    worker & trainer --> pg
    connector --> dbs
    agent <--> pg <--> tools
    agent --> llm
    memory <--> pg
    memory -.-> vec
```

The design follows four ideas:

- **PostgreSQL holds the truth.** Runs, permissions, memories and the audit log live in one place. Temporal moves the work along; it does not decide what is allowed.
- **Only three services connect to outside systems,** each for one purpose: the connector for your databases, the agent for the language model, the memory service for an outside vector store. The services that analyze your files have no route to the internet.
- **A crash loses nothing that was finished.** Each step saves its result once, with a checksum. After a restart the run continues from there.
- **The same checks apply to every plan,** whether the built-in rules, a language model or a person wrote it.

| Layer | Technology | Why |
|---|---|---|
| Workspace | React 19, TypeScript, Vite | One page for analysts, developers and admins |
| API | FastAPI, Python | Typed; the web client's types are generated from it |
| Orchestration | Temporal | Retries, pauses, schedules and recovery |
| Agent | Google ADK | Typed tools around any model: local rules, Gemini, OpenAI-style, Anthropic |
| Records | PostgreSQL 17 | Transactions, one source of truth |
| Files | S3-compatible storage; SeaweedFS locally | Works with the storage you already have |
| Data | Polars, DuckDB | Fast on one machine |
| Models | scikit-learn, PyTorch, ONNX Runtime | Well-known methods, portable results |
| Embeddings | all-MiniLM-L6-v2, ONNX, on your server | Search by meaning without sending text away |

The [decisions](docs/architecture/decisions.md) record why each was chosen and what would change it.

## How a run works

![The stages of a run, with data moving through them](docs/images/run-flow.svg)

1. **Inspect and profile.** The file is read in a separate, limited process. Luna gets facts about the columns, not the rows.
2. **Plan.** Luna picks the stages that fit your data and your goal, with a reason for each. The plan is checked before anything runs.
3. **Clean.** Values are put into one form, repeats are resolved, gaps are assessed. If a decision needs a person, the run waits for a reviewer.
4. **Explore, and train if you asked for it.** Findings are measured. If the data has a date to go by, models are trained on older records and tested on newer ones.
5. **Verify and publish.** A model must give the same answers in its downloadable form, or it has no download.

```mermaid
sequenceDiagram
    actor You
    participant API
    participant DB as PostgreSQL
    participant T as Temporal
    participant W as Workers
    participant S as Storage
    You->>API: Start a run
    API->>DB: Save the run and the order to start it, together
    DB-->>T: The dispatcher delivers the order
    loop Every stage
        T->>W: Do this stage
        W->>S: Write results, read them back
        W->>DB: Save result, checksum and event, together
    end
    DB-->>You: Progress, live in the browser
    Note over T,W: If a worker stops, Temporal gives the stage to another.<br/>A result that was already saved is used, not made twice.
```

![The plan of a run](docs/images/plan.png)

## How the agent is built

Luna does two jobs. Both use [Google's Agent Development Kit](https://google.github.io/adk-docs/) (ADK), and in both the agent can only act through a short list of typed tools.

### Planning a run

The planner is one ADK agent with five tools:

| Tool | What it does |
|---|---|
| `observe_dataset` | Reads facts about the columns: types, gaps, repeats. Columns have aliases such as `c4` |
| `list_stages` | Lists the stages that exist and their settings |
| `load_skill` | Opens written advice, for example on repeats or missing values |
| `check_plan` | Asks the compiler whether a draft is valid |
| `submit_plan` | Hands in the plan. An invalid one is refused with the reasons |

**By default no language model is involved.** A set of built-in rules drives the same agent and the same tools. It is predictable, free, and sends nothing anywhere. An admin can let a language model plan instead. If that model fails or proposes something invalid, the built-in rules take over and the plan says so.

### Ask Luna: answering questions

```mermaid
flowchart LR
    you([Your question]) --> q[("PostgreSQL")]
    q --> agent["<b>agent</b><br/>ADK agent.<br/>Reaches the model,<br/>cannot open files"]
    agent <--> llm["Language model"]
    agent -->|"asks for a tool"| q2[("PostgreSQL")]
    q2 --> tools["<b>tools</b><br/>Checks your role again,<br/>reads data and results.<br/>Cannot reach the internet"]
    tools -->|"figures, no rows"| q2
    agent -->|"answer, word by word"| you2([You])
```

The part that talks to the model never touches your files, and the part that touches your files never talks to the model. Luna can:

- **look up** data, results, decisions and memories,
- **work out** new figures. The model fills in a form (measure, group, filter), and our code turns it into a query. The model never writes SQL,
- **suggest** a run, a training or a workflow. You see a card with exactly what would happen, and nothing starts until you confirm.

Ask Luna needs a language model, which an admin connects under **Settings**: Anthropic, OpenAI, Google, Azure, or one on your own network such as Ollama. Everything else works without one.

### Skills and plugins

- **Skills** are written instructions in the open [Agent Skills](https://agentskills.io) format that teach Luna how your organization works. They are advice for a language model; they cannot skip a check. Scripts are refused.
- **Plugins** are one file with a skill, preset options and sometimes a workflow. They hold settings, never code.

Only admins add them; everyone uses them. See [memory, skills and plugins](docs/customer/memory-skills-plugins.md).

## How memory works

Luna remembers **facts about your files, not the files themselves**. When a similar file arrives next month, Luna can say what was declared last time, which problems came up and how the last model did.

```mermaid
flowchart LR
    subgraph save["Saving"]
        run["A run finishes"] --> facts["Code picks typed facts:<br/>layout, declarations,<br/>problems, stages, results"]
        note["Someone adds a note"] --> guard["Refused if it holds an address,<br/>a long number or a<br/>common value of the data"]
        facts --> pg[("<b>PostgreSQL</b><br/>text and source")]
        guard --> pg
        pg --> embed["<b>Memory service</b><br/>all-MiniLM-L6-v2<br/>text → 384 numbers"]
        embed --> pg
    end
    subgraph find["Finding"]
        ask["New file or question"] --> vec["The same model turns it<br/>into 384 numbers"]
        vec --> cos["Compare with the saved ones<br/>(cosine similarity)"]
        pg -.-> cos
        cos --> top["The closest few,<br/>permissions checked"]
        top --> luna["Luna uses them<br/>as evidence"]
    end
```

**What is saved.** Eight kinds: layout, declarations, problems found, stages chosen, model results, changes since last time, review decisions, and notes. The facts from runs have a strict type with no place for a row, a value or a file name. Column names are kept.

**How a memory becomes searchable.** An *embedding* is a list of numbers that stands for the meaning of a text; texts with similar meanings get similar numbers.

1. The memory's sentence is saved in PostgreSQL.
2. The memory service runs a small sentence model, `all-MiniLM-L6-v2`, **on your own server**. It was fetched when the image was built, is checked against a fixed checksum, and needs no internet.
3. The model returns 384 numbers. They are stored beside the sentence, with the ID of the model that made them. If the model ever changes, all vectors are made again.

**How a memory is found.** Your question gets its own 384 numbers, which are compared with those of the saved memories. Close enough means a cosine similarity of 0.3 or more; memories that contain the same words count as well. If the memory service is down, the words alone are used. When you search or ask Luna, you get memories of the project you are in. When Luna plans a run, it may use facts from similar files in all projects of your organization, but no notes. Memories of other organizations are never read.

**How it stays right.** A later run that confirms a fact strengthens it, and one that contradicts it replaces it. You can read, correct and delete every entry, and see which runs it came from and where it was used. **Deleting a file deletes everything learned from it.** A project keeps up to 200 memories and an organization 2,000.

**With Qdrant or Pinecone.** An admin can let either one do the search. It receives only the numbers and random IDs, never the text. Each answer is looked up again in PostgreSQL with your organization's ID, so a wrong answer cannot show another organization's memory.

![The Memory page](docs/images/memory.png)

## Organization artifacts

Every run produces files: cleaned data, a quality report, charts, a report, models. These are its **artifacts**. Choose **Save** beside one and it joins your organization's collection under **Settings**, with a name and a note, for colleagues who are allowed to open it.

```mermaid
flowchart LR
    stage["A stage finishes"] -->|"1 write, then read back<br/>to verify"| s3[("Object storage<br/>the file itself")]
    stage -->|"2 save the record"| art["<b>artifacts</b><br/>kind, size, SHA-256,<br/>run and stage it came from"]
    art -->|"Save for the organization"| lib["<b>library_items</b><br/>name, note, who, when"]
    lib --> who{"Allowed to<br/>open it?"}
    who -->|yes| dl["Download through the API"]
    who -->|no| no["Entry visible,<br/>download refused"]
```

- **The file is kept once.** The collection points to it, and it stays linked to the run, the data version and the person.
- **Being listed is not permission.** Row-level data and models need their own permissions, checked at every download. There are no storage links that could be passed on.
- **Deleting the source data deletes its artifacts,** the saved ones too.

![Organization artifacts under Settings](docs/images/artifacts.png)

## Models

Choose **Build models**, and DataFlowAI measures your columns and lists what they can support. You pick one or several models; each says in plain words how good it is, what it looks at, and when not to use it.

| Your question | Models |
|---|---|
| Yes or no, a category, or an amount | Linear, nearest neighbours, random forest, extremely randomized trees, gradient boosting, neural network |
| A forecast | Trend and season (Holt-Winters), random forest, gradient boosting |
| Groups of similar records | K-means, Gaussian mixture, hierarchical clustering |
| Unusual records | Isolation forest, local outlier factor |

A downloaded model is a zip with the model as a Python pickle file, a script to use it, exact package versions, instructions, and the reasons for and against it. When a portable ONNX copy gives the same answers, it is included. **Opening a pickle runs code, so open only files from people you trust.**

## Connect your data

| Source | Notes |
|---|---|
| Files | CSV, Excel, JSON, Parquet, Arrow, ORC, Avro, also packed. [All formats](#files-it-reads) |
| Databases | PostgreSQL, MySQL, MariaDB, MongoDB |
| Storage | S3-compatible buckets |
| Web | A file or JSON service at an address |

An admin adds a connection and approves its server; others import from it without seeing the password. You choose tables and columns, never free SQL, and later imports can bring only new rows. See [connections and automatic runs](docs/operator/connections.md).

![Integrations](docs/images/integrations.png)

## Security and privacy

| Topic | What is in place |
|---|---|
| **Your data stays with you** | Everything runs on your server. Nothing is sent out unless an admin connects a service, and the page then lists what is sent |
| **What a language model sees** | Column names, file names, your words and totals, never the rows of your data. Categories appear as `value_3` unless an admin allows them. When it plans runs, columns have aliases |
| **Small groups** | Luna's answers and the dashboards hide figures that rest on very few records |
| **Roles** | Viewer, analyst, reviewer, developer, admin. Only admins add connections, skills, plugins, memory stores and the language model. Raw rows and model downloads need separate permissions |
| **Sign-in** | Email and password with one-time invitation links, or your identity provider (OpenID Connect) |
| **Uploads** | Scanned for malware, read in a separate process with limits on memory and time. Macros and password-protected files are refused |
| **Network** | Workers have no route to the internet. Outside addresses are approved by an admin and checked at every connection; DataFlowAI's own services and cloud metadata addresses are always refused |
| **Stored passwords and keys** | Encrypted, and never shown again |
| **Traceability** | An audit log that can only be added to. A checksum on every result |
| **Deletion** | Deleting a file removes what was made and learned from it. When a backup is restored with the deletion list, files, accounts and connections removed since then stay removed |

| Role | Can |
|---|---|
| Viewer | Read results, memory, skills and plugins |
| Analyst | Also add data, run analyses, train models, build dashboards and workflows |
| Reviewer | Also decide reviews and read the audit log |
| Developer | An analyst who also watches the system and lets other systems start runs |
| Admin | All of this, and people, connections, skills, plugins, memory, the language model and the rules |

## Observability

- **Timeline,** in every run: how long each step waited and worked, every attempt, and what happened after a failure.
- **System,** for developers and admins: the state of each part, work waiting in line, failures, disk space and alerts.
- **Temporal's own dashboard,** read-only, opened from System: every event of every workflow.
- **Metrics and traces** can go to your own OpenTelemetry collector. They hold no data from your files.

![The System page](docs/images/system.png)

## Test results and limits

The product was tested as a whole, in a real browser and on real servers. On the version in this repository:

- **263 checks** of the complete journey in a browser passed, from sign-up to dashboard, at three screen widths.
- **Recovery** was tested by killing workers in the middle of their work, and **restore** by bringing a backup into an empty installation.
- **More than 1,300 automated tests** cover the rules, the data work, the models, permissions and connections.
- **Security scans** of the code, the dependencies, the configuration and the six images leave no open finding. What was reviewed and accepted is listed with its reason.

**What you should know before relying on it:**

- No real language model has been tried with this version. Ask a few questions whose answers you know before you open Ask Luna to others.
- It runs on one server. Load with many people, or with many large files, has not been measured.
- Before production, some steps belong to your own installation, such as separate database accounts, a sandbox for each file job, a penetration test and your own backups.

The [verification record](docs/verification.md) lists every result, what was not tested, and who closes each open point. The [roadmap](ROADMAP.md) shows what we would build next.

## Files it reads

| Kind | Names | Notes |
|---|---|---|
| Delimited text | `.csv` `.tsv` `.tab` `.psv` `.txt` | Comma, semicolon, tab or vertical bar, found from the content |
| Excel | `.xlsx` `.xls` | First visible sheet that holds a table, preferring one with several columns. Saved values only: formulas are not evaluated and links are not followed |
| JSON | `.json` `.jsonl` `.ndjson` | A list of records, an object that holds one such list, or one record per line |
| Columnar | `.parquet` `.arrow` `.arrows` `.feather` `.ipc` `.orc` `.avro` | Whole numbers, decimals, dates and time zones keep their exact value |
| Packed | `.gz` `.zst` `.bz2` after a text name, or `.zip` | A zip must hold exactly one table |

Fields of a nested object become columns such as `address.city`. Lists and anything deeper are kept as JSON text. Workbooks with macros or a password, OpenDocument files, PDFs, images and text documents are refused with the reason. Limits are in the [operator guide](docs/operator/runbook.md#file-limits).

## For developers

### Where things are

| Path | Contents |
|---|---|
| `apps/web` | React workspace; API types are generated from `packages/contracts/openapi.json` |
| `apps/api` | HTTP API, event stream and outbox dispatcher |
| `apps/worker` | Temporal worker and the isolated job process |
| `packages/luna_domain` | Contracts, node registry, plan compiler, receipts. No I/O |
| `packages/luna_agent` | Planner on Google ADK: a local rules model by default, an optional hosted model |
| `packages/luna_assistant` | Ask Luna: talks with the language model an admin connected, used only by the agent service |
| `packages/luna_abilities` | What Luna can look up or suggest in a conversation, with the rights of the person who asked |
| `packages/luna_workflows` | Deterministic orchestration |
| `packages/luna_activities` | Storage, idempotent commits, job supervision |
| `packages/luna_analysis`, `packages/luna_models` | Data and model jobs, run without credentials |
| `packages/dataflow_model` | The code that ships inside every model download |
| `packages/luna_connect` | Checks and pins the address of an outside server; readers for customers' databases, buckets and web addresses, used only by the connector service |
| `packages/luna_memory` | Memory service: vectors, search, and outside vector stores |
| `packages/luna_platform` | Settings, accounts, PostgreSQL, object storage, signing, scanning, memories, skills and plugins |
| `docs/` | [Analyst walkthrough](docs/customer/walkthrough.md), [memory, skills and plugins](docs/customer/memory-skills-plugins.md), [operator guide](docs/operator/runbook.md), [sign-in](docs/operator/sign-in.md), [connections](docs/operator/connections.md), [decisions](docs/architecture/decisions.md) |

### Check a change

```
python scripts/check.py          # lint, types, import boundaries, unit tests, web tests and build
python scripts/check.py --e2e    # also the end-to-end suite, on its own stack at port 7390
python tests/integration/servers.py up postgres storage && uv run pytest tests/integration    # connections, against real servers
LUNA_TEST_DATABASE_URL=… uv run pytest tests/database   # SQL, against an empty PostgreSQL you start for it
python scripts/scan.py           # static analysis, dependency, secret, configuration and image scans
```

The end-to-end stack stays up afterwards. Remove it and its data with `LUNA_PROJECT=dataflow-test python scripts/luna.py reset`.

This is a private repository. The product reports no usage to anyone. It contacts an outside server only after an admin has connected a data source, a memory store or a language model, or after whoever runs it has set up an identity provider, a planning model or a collector for traces and metrics.

The same checks run on GitHub for every change:

| Workflow | What it does |
|---|---|
| [CI](.github/workflows/ci.yml) | Lint, contracts, Python and web tests, tests on a real database, connections against seven real servers |
| [Security](.github/workflows/security.yml) | Static analysis, secrets, dependencies and configuration, plus CodeQL. Also every Monday |
| [Full app](.github/workflows/full-app.yml) | Builds all images, starts the app and uses it in a browser, through the API, and while parts are killed. Also every Monday |

### Documentation

| For | Read |
|---|---|
| Analysts | [Walkthrough](docs/customer/walkthrough.md) · [Memory, skills and plugins](docs/customer/memory-skills-plugins.md) |
| Whoever runs it | [Operator guide](docs/operator/runbook.md) · [Sign-in](docs/operator/sign-in.md) · [Connections](docs/operator/connections.md) |
| Architects and security | [Decisions](docs/architecture/decisions.md) · [Verification record](docs/verification.md) |

## Contribute

Issues, ideas and pull requests are welcome. [CONTRIBUTING.md](CONTRIBUTING.md) explains the set-up and the rules the code follows. The [roadmap](ROADMAP.md) lists what could come next, in order, and marks what is good to begin with. For example:

- **Try a language model** with Ask Luna and report what works. Nobody has done this with the current version yet.
- **Measure** large files or many users.
- **Add a skill or a plugin** for your field. They are plain text files; see [the guide](docs/customer/memory-skills-plugins.md).

Please report security problems [privately](SECURITY.md).

## License

DataFlowAI is released under the [MIT License](LICENSE). The open-source packages it uses keep their own licenses, listed in the [third-party notices](THIRD-PARTY-NOTICES.md).
