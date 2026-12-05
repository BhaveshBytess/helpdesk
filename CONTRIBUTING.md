# Contributing

Helpdesk is a local/research release candidate. Contributions should preserve
its conservative safety boundaries and its reproducible local workflow.

## Before you start

- Read the [README](README.md), especially the security and deployment
  limitations.
- Check the current [changelog](CHANGELOG.md) and engineering evidence before
  changing behavior that affects routing, security, SLAs, or reply review.
- Do not add customer data, credentials, databases, model weights, runtime
  binaries, generated archives, or withheld/private evaluation material.
- Do not present synthetic evaluation results as production, linguistic, model
  quality, or safety certification.

## Development setup

Use CPython 3.12 and the locked dependency set:

```powershell
uv sync --python 3.12 --no-python-downloads --locked --dev
```

Run the checks before opening a pull request:

```powershell
uv run --python 3.12 --no-python-downloads --locked pytest
uv run --python 3.12 --no-python-downloads --locked ruff check .
uv run --python 3.12 --no-python-downloads --locked ruff format --check .
```

Use a disposable database and runtime directory for local smoke tests. Keep
provider credentials in process-scoped environment variables or a secret
manager; never commit them.

## Pull requests

Keep changes focused and explain the user-visible or safety-relevant reason
for the change. Include:

- a short summary of the behavior changed;
- tests and checks run, including any intentionally omitted check;
- migration, configuration, data-retention, or security implications;
- updated documentation or changelog entries when the user-facing contract
  changes.

Changes to routing, authentication, CSRF, provider boundaries, request
handling, persistence, or evaluation policy require focused regression
coverage. Do not weaken a test, remove an assertion, or lower a verification
threshold to make a check pass.
