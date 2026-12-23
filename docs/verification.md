# Verification record

What was tested, on 23 December 2026, on one Windows computer with Docker Desktop. All data in the tests is made up by the repository's own generator. A result counts only for what the row says.

The full app was built from internal revision `687a45c`. After that, tests, documents, the license, one comment in the code, and the scripts that start and restore the app changed.

## On Linux, for every change

Since 24 December 2026 GitHub repeats most of this on a new Linux computer for each change: [CI](https://github.com/Vishwas-Chakilam/DataFlow-AI/actions/workflows/ci.yml), [the full app](https://github.com/Vishwas-Chakilam/DataFlow-AI/actions/workflows/full-app.yml) and [security](https://github.com/Vishwas-Chakilam/DataFlow-AI/actions/workflows/security.yml). Their pages show the current state. The full app is built there from nothing, started, used in a browser, attacked, interrupted, backed up and restored into an empty installation.

The first runs found a fault that the Windows computer had hidden: with some versions of Docker Compose the start command and the restore ended with an error although the app was running. Both were corrected.

## Results on the Windows computer

| Area | What was exercised | Result |
|---|---|---|
| Browser journey | Sign-up, invitations, upload, a run with a page reload and a lost connection, every result page, repeat with next month's file, workflows, model training, dashboards, joining files, memory, System, each role, three screen widths | 263 checks passed, 0 failed |
| First start from a fresh copy | The README's steps: get the code, start, open the printed link, sign up, upload a file, read the findings | Passed on Windows |
| Accounts and roles | Invitations, passwords, what each role may do | 15 passed |
| Security | Access across organizations, uploads that attack, deletion, quotas, sessions | 19 passed |
| Single sign-on | Against a real OpenID Connect server (Keycloak), over TLS, in a stack of its own | 15 passed. One of them was corrected and run again by itself: it expected a list of development accounts that no longer exists |
| Analysis from file to model | Row accounting, evidence of every stage, a downloaded model used without a network in an empty container, next period compared | 10 passed. The empty-container test first ran into its ten-minute limit, because it unpacked thousands of files into a slow shared folder. It passed after it was changed to use a Docker volume |
| Recovery | Workers killed in the middle of a stage, lost messages, restarts | 9 passed, run alone. In an earlier round one failed because tests running beside it used up the fault it had planted |
| Backup and restore | Backup, deletion and a switched-off account afterwards, restore into an empty installation | All 8 checks passed. All 14 result files came back byte for byte, and what was deleted or switched off stayed that way |
| Findings and dashboards | Figures, corrections, new data, deletion | 5 passed |
| Memory, skills and plugins | Saving, searching, using, deleting, imports that are refused | 9 passed |
| Ask Luna | Conversations with a scripted model that follows the provider's protocol | 11 passed, 4 skipped: they need a real model |
| Connections in the full app | PostgreSQL: approve, connect, import, new rows only, automatic runs | 14 passed |
| Connections, one by one | PostgreSQL, MySQL, MariaDB, MongoDB, S3-compatible storage and web addresses on real servers; schedules on a real Temporal server | 41 passed |
| File formats, joining files | Every listed format, joins with and without repeats | 4 passed |
| Python tests without a stack | Rules, plans, agent, memory, analysis, models, exports, replay of recorded workflows | 1,100 passed, 8 skipped |
| Tests on a real database | Statements, conversations, permissions | 201 passed |
| Web tests | Components and pages | 160 passed |

## Security scans

Run on the final code and images.

| Scan | Open findings |
|---|---|
| Semgrep and Bandit, static analysis | 0. 115 were reviewed one by one and accepted with a written reason in `infra/scan-accepted.json` |
| Gitleaks, secrets | 0. One test value was reviewed and accepted |
| npm audit and Trivy, dependencies | 0 |
| Trivy, configuration | 0 |
| Trivy, the six images built here | 0 high or critical ones that have a fix |

These are automated scans. They do not replace a penetration test and are no certificate of compliance with a standard.

## Not tested

- **A real language model.** No request to Anthropic, OpenAI, Google, Azure or Ollama has been made with this version.
- **Qdrant and Pinecone** with a live account. The code was tested against stand-ins.
- **SQL Server** has a reader but is not offered, because it was never tested against a server.
- **Load.** One computer and a few people at a time. No figures for many users or very large files.

## Before a pilot or production

| Gate | Who decides or acts | State |
|---|---|---|
| Try the chosen language model with questions whose answers are known | Product owner | Open |
| Run each file job in its own sandbox. Today it is a separate, limited process under the same system user | Platform owner | Open |
| Separate database accounts for the agent, tools and workers | Platform owner | Open |
| Customer's own storage, database service, TLS and secret store in place of the local ones | Platform owner | Open |
| Current malware signatures through a mirror | Platform owner | Open |
| Backup and restore on the customer's installation | Operations | Open. Passed on the test installation only |
| Penetration test, privacy review and retention rules | Security owner | Open |
| Load test with the customer's file sizes and number of people | Operations | Open |
| Check a model's predictions against real outcomes | Data owner | Open |

## Known limits

- A person who asks many questions can sometimes work out a small group's figure by subtracting one answer from another.
- When clocks go back, the page can show the next start of a daily automatic run one hour early in some time zones.
- After a restore, single memories, conversations and dashboards that were deleted since the backup are there again, and keys that were replaced must be entered again.

## Repeat it

`python scripts/check.py --e2e` runs the tests, and `python scripts/scan.py --images` the scans. `tests/integration/servers.py` starts the servers for the connection tests.
