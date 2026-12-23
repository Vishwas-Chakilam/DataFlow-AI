# Security

## Report a problem

Please report it privately: open the repository's **Security** tab and choose **Report a vulnerability**. Do not open a public issue.

Tell us which version or commit you used, what an attacker could do, and the steps to repeat it. Use made-up data. Please give us time to fix the problem before you publish it.

## Supported versions

Fixes go to `main`. There are no older releases with support.

## What to know before you run it

- The stack in `infra/compose` is made for one computer and listens on that computer only. Before you open it to a network, read the [operator guide](docs/operator/runbook.md) and the open points in the [verification record](docs/verification.md).
- Each file is read in a separate, limited process, but not in a sandbox with a kernel boundary of its own. Do not accept files from strangers without adding one.
- A downloaded model is a Python pickle file, and opening one runs code. Open only files from people you trust.

Every push is scanned for flaws in the code, secrets, vulnerable dependencies and unsafe configuration. [How it is built](docs/architecture/decisions.md) describes the boundaries between the services.
