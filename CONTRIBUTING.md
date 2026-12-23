# Contributing

Thank you for helping. Bug reports, questions, documentation and code are all welcome.

## Before you start

- **A bug or an idea:** open an [issue](https://github.com/Vishwas-Chakilam/DataFlow-AI/issues/new/choose). For anything larger than a small fix, do this before you write code, so that nobody works in vain.
- **A security problem:** do not open an issue. See [SECURITY.md](SECURITY.md).
- **Data:** never attach real customer data, names or passwords. `uv run python tests/fixtures/generate.py` makes sample files.

## Set up

You need Python 3.12, [uv](https://docs.astral.sh/uv/), Node 22.12 or newer, and Docker for the full app.

```
git clone https://github.com/Vishwas-Chakilam/DataFlow-AI.git
cd DataFlow-AI
uv sync
npm ci --prefix apps/web
python scripts/luna.py up
```

## Make a change

1. Create a branch from `main`.
2. Change one thing, and add a test that fails without your change.
3. Run the checks. They are the same ones GitHub runs.

```
uv run python scripts/check.py          # lint, types, import boundaries, unit tests, web tests and build
uv run python scripts/check.py --e2e    # also the whole app, on a stack of its own at port 7390
```

4. If you changed the API, run `uv run python scripts/export_openapi.py` and `npm run gen --prefix apps/web`, and commit both results.
5. Open a pull request. Say what changes for the person using the app, and how you tested it.

## Rules the code follows

The [decisions](docs/architecture/decisions.md) explain the reasons. In short:

- Permissions are decided in application code, never by a prompt.
- Rows of a customer's data never go to a language model, a log, a workflow's history or a trace.
- Every plan passes the same compiler, whoever wrote it.
- Database changes are new files in `db/migrations`. A migration that was released is never edited.
- Text on the screen is plain language. A reader who knows no statistics should understand it.
- A new dependency needs a reason in the pull request, and a license that fits the MIT license.
- A scan finding is fixed, or accepted with a written reason in `infra/scan-accepted.json`.

By contributing you agree that your work is released under the [MIT License](LICENSE). Be kind and assume good intent; maintainers may remove comments that are not.
