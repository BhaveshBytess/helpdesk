# Helpdesk

> A local, server-rendered multilingual helpdesk workspace with
> human-confirmed routing, SLA visibility, reviewable replies, and bounded
> operational reporting.

**Status: local/research release candidate — not production-ready.**

This public source snapshot is designed for controlled local evaluation, not as a
hosted
customer-support service. The default workflow is AI-disabled, loopback-only,
and manually operated. Optional reply generation produces a draft for human
review; it never sends customer communication.

| | |
| --- | --- |
| Runtime | CPython 3.12.x |
| Dependency source of truth | [`uv.lock`](uv.lock) |
| Storage | Local SQLite with SQLAlchemy and Alembic |
| Default bind | `127.0.0.1:8000` |
| License | No project license grant; see [`LICENSE-NOTICES.md`](LICENSE-NOTICES.md) |

## Contents

- [Capabilities](#capabilities)
- [Quick start](#one-command-local-install-and-bootstrap)
- [Configuration](#configuration)
- [Workflows](#normal-workflows)
- [AI reply generation](#optional-ai-reply-generation)
- [Security and limitations](#security-and-deployment-limitations)
- [Development](#development-checks)
- [Contributing and support](#contributing-and-support)

## Capabilities

- **Languages:** English (`en`), Hindi (`hi`), and Bangla (`bn`).
- **Language forms:** English, native Hindi, Hinglish, native Bangla, and
  Banglish.
- **Classification:** language, language form, script, category
  (`billing`, `technical`, `security`, `account`, `other`), and urgency
  (`low`, `normal`, `high`, `urgent`).
- **Forms and workflows:** public ticket intake; authenticated agent queues;
  queue/status/urgency/severity/operational-priority filters; ticket detail;
  internal notes; status changes; correction/review records; routing-rule
  administration; operational reports; administrator/user settings; manual
  replies; and human-reviewed AI reply drafts.
- **Storage:** local SQLite through SQLAlchemy and Alembic. The installer
  creates repeat-safe queues, routing rules, and the synthetic sample corpus.

The classifier is local and statistical. It does not require a model download
or a network provider. The optional provider is a reply-generation adapter
only; it does not replace classification, override security policy, or send
email.

## System requirements

- Windows, macOS, or Linux with a working shell.
- CPython **3.12.x**. The project intentionally requires `>=3.12,<3.13`.
- [`uv`](https://docs.astral.sh/uv/) installed separately and available on
  `PATH`. The installer uses `--no-python-downloads`, so it will not install
  Python for you.
- A writable checkout and enough disk space for the locked virtual environment.
- No Docker, external database server, model weights, GPU, or API key is
  required for the default/manual mode.

The lockfile is the dependency source of truth. Do not use an unlocked
dependency install for a reproducibility check.

## One-command local install and bootstrap

From the repository root, run:

```powershell
uv run --python 3.12 --no-python-downloads --locked `
  python scripts/install.py --admin-email admin@example.com
```

The command synchronizes the locked environment, creates the local runtime
directories, applies migrations, seeds queues/routing rules/sample data,
bootstraps the administrator, and starts Uvicorn on
`http://127.0.0.1:8000`. The launcher prompts for the administrator password
without echoing it when the terminal is interactive. It never accepts a
password as a command-line argument or writes it to a file.

For non-interactive setup, provide the password through a process-scoped
environment variable and remove it after the command:

```powershell
$env:HELPDESK_ADMIN_PASSWORD = '<secret supplied by your secret manager>'
uv run --python 3.12 --no-python-downloads --locked `
  python scripts/install.py --admin-email admin@example.com --no-start
Remove-Item Env:HELPDESK_ADMIN_PASSWORD
```

Use `--no-start` to install, migrate, seed, and bootstrap without starting the
server. Useful options include `--port`, `--data-dir`, `--database`,
`--dataset`, `--runtime-dir`, and `--admin-password-env`. The launcher accepts
only loopback hosts (`127.0.0.1`, `localhost`, or `::1`).

After a no-start installation, start the app explicitly:

```powershell
$env:HELPDESK_DATABASE_URL = 'sqlite:///data/helpdesk.db'
uv run --python 3.12 --no-python-downloads --locked `
  uvicorn helpdesk.app:app --app-dir src --host 127.0.0.1 --port 8000 `
  --no-proxy-headers
```

The installer normally sets the database URL in the process before starting
Uvicorn and disables forwarded-header trust unless an explicit validated proxy
list is configured. If you start Uvicorn yourself, set the database URL
explicitly and keep `--no-proxy-headers` unless traffic comes through a known
proxy. In that case, enable proxy headers only with the proxy's exact IP
addresses through both Uvicorn's `--forwarded-allow-ips` option and
`HELPDESK_TRUSTED_PROXY_IPS`; never trust arbitrary client-supplied addresses.

## Configuration

Configuration precedence is:

```text
call-site overrides > persisted administrator overrides > environment > defaults
```

For a direct process launch, environment values are the practical interface.
The important application settings are:

| Variable | Default | Notes |
| --- | --- | --- |
| `HELPDESK_BIND_HOST` | `127.0.0.1` | Bind address; keep loopback for local use. |
| `HELPDESK_PORT` | `8000` | TCP port. |
| `HELPDESK_DATABASE_URL` | `sqlite:///helpdesk.db` | Local SQLite URL; no query/fragment or remote DB driver is accepted. |
| `HELPDESK_CSRF_SECRET` | ephemeral process secret | Use a stable secret of at least 32 bytes for a multi-process/deployed service. |
| `HELPDESK_COOKIE_SECURE` | `false` | Set `true` when cookies are delivered only over HTTPS. |
| `HELPDESK_ENABLE_HSTS` | `false` | Enable only when HTTPS is correctly terminated. |
| `HELPDESK_TRUSTED_PROXY_IPS` | empty | Comma-separated proxy IPs; do not trust arbitrary forwarded headers. |
| `HELPDESK_MAX_REQUEST_BODY_BYTES` | `262144` | Bounded request body, maximum `16777216`. |

Do not commit `.env` files, credentials, database files, model files, or
runtime binaries. Prefer a secret manager or a short-lived process environment.

## Normal workflows

1. Open `/` and submit a customer name, email, subject, and message.
2. The application stores the ticket and immutable initial classification/
   routing evidence. Every initial route is provisional until a trusted human
   confirms it or records a reroute. Low-confidence or security-sensitive
   cases go to triage or review rather than being silently forced into an
   ordinary queue.
3. Sign in at `/login`, then use `/agent/queues` to filter and open tickets.
4. On the ticket detail page, inspect queue, classification, urgency,
   operational priority, SLA, provisional routing review deadline, routing
   evidence, status history, customer messages, internal notes, and
   corrections.
5. Confirm the proposed route with a reason, or use the correction form to
   reroute it. Route confirmation and reroutes are append-only human audit
   events; a classification-only correction does not silently confirm routing.
6. Add an internal note or update status as appropriate. Internal notes are
   not customer-visible and do not satisfy the first-response SLA.
7. Either write a manual reply or, if a provider is configured, generate a
   draft. Review and edit the draft; approval records the exact reviewed text
   locally. This application does not send email or contact a customer.
8. Use `/agent/reports` for bounded operational reporting. Administrators can
   manage users/settings and routing rules from the links in the workspace.

All state-changing browser forms use CSRF protection. The public intake and
agent workflow are intentionally server-rendered and local.

## Optional AI reply generation

The provider is disabled unless a complete endpoint/model configuration is
present (or `REPLY_PROVIDER_ENABLED=true`). It expects an
OpenAI-compatible `POST /v1/chat/completions`-style endpoint and reads only
customer-visible conversation turns plus declared ticket context. Internal
notes, fixture identifiers, and expected evaluation outcomes are excluded.

### Local provider

Acquire and verify any model/runtime separately, outside this checkout. The
repository does not ship model weights or a runtime. For a localhost
OpenAI-compatible server:

```powershell
$env:REPLY_PROVIDER_ENABLED = 'true'
$env:REPLY_PROVIDER_ENDPOINT = 'http://127.0.0.1:8080/v1/chat/completions'
$env:REPLY_PROVIDER_MODEL = 'approved-local-model-alias'
$env:REPLY_PROVIDER_TIMEOUT_SECONDS = '10'
$env:REPLY_PROVIDER_MAX_TOKENS = '512'
```

Loopback HTTP is allowed for local inference. Bind the model server to
`127.0.0.1`, not `0.0.0.0`. The provider validates response size, output
length, token bounds, temperature, and timeout (default 10 seconds, maximum
120 seconds). A draft is never auto-sent.

### Remote provider

Remote endpoints must use HTTPS and must pass the configured host allowlist:

```powershell
$env:REPLY_PROVIDER_ENABLED = 'true'
$env:REPLY_PROVIDER_ENDPOINT = 'https://provider.example/v1/chat/completions'
$env:REPLY_PROVIDER_MODEL = 'approved-model'
$env:REPLY_PROVIDER_ALLOWED_HOSTS = 'provider.example'
$env:REPLY_PROVIDER_REQUIRE_HTTPS = 'true'
$env:REPLY_PROVIDER_API_KEY = '<process-scoped-secret>'
```

The key value is read from the named environment variable and is not persisted
in provider settings. Remote use introduces transfer, retention, residency,
prompt-injection, availability, vendor-change, and cost risks. Obtain
deployment/privacy approval before sending customer text to a remote service.

## Manual AI-disabled mode

Manual mode is the default and is the recommended safe smoke path:

1. Leave `REPLY_PROVIDER_ENABLED` unset/false and do not set an endpoint/model.
2. Use the normal intake and agent queue workflow.
3. On a ticket, use **Write a manual reply**.
4. Review and submit the text. It is recorded in the local database as a
   customer-visible reply, but no email, webhook, or external delivery occurs.

Trying to generate an AI draft while the provider is disabled returns a clear
unavailable message; it does not fabricate text. A provider timeout, invalid
response, or provider failure also leaves the ticket available for a manual
reply and records a failure rather than silently treating a draft as success.

## Troubleshooting

- **`uv` not found:** install `uv` separately and reopen the shell so it is on
  `PATH`.
- **Python version error:** install/use CPython 3.12 and rerun the exact
  `uv run --python 3.12 --no-python-downloads --locked ...` command.
- **Password/bootstrap error:** set `HELPDESK_ADMIN_EMAIL` or pass
  `--admin-email`; for a non-interactive terminal set the password environment
  variable named by `--admin-password-env`.
- **Migration/database error:** verify the database parent is writable, the
  SQLite URL is local, and no other process holds a conflicting lock. Use a
  fresh `--database` path for a disposable smoke test.
- **Port already used:** choose another loopback port with `--port` or
  `HELPDESK_PORT`.
- **CSRF failures:** use the same browser session that loaded the form; behind
  a proxy, configure HTTPS/cookie settings and trusted proxy IPs explicitly.
- **Provider unavailable:** check endpoint, model, allowlist, HTTPS policy,
  API-key variable name, and that the endpoint is reachable. A local provider
  must listen on `127.0.0.1`; a remote provider must use HTTPS.
- **Provider timeout/invalid output:** preserve the failure evidence, use a
  manual reply, and do not increase limits until the provider and deployment
  have been reviewed.
- **Missing classifier data:** keep `data/tickets.jsonl` and
  `data/splits.json` present; these are the synthetic frozen training/sample
  inputs used by the local baseline.

Health checks are `/health` (process response) and `/ready` (process plus a
queryable database). A successful health check alone is not database readiness.

## Security and deployment limitations

This is a local/research release candidate. Before any shared or production
deployment, an owner must provide TLS/HSTS and proxy configuration, stable
CSRF/session-secret handling, credential rotation, authorization review,
tenant isolation, distributed rate limiting, database backup/restore,
monitoring, audit-retention rules, request/log redaction, and an external
delivery design. The built-in rate limits are process-local. Do not expose the
development server directly to the public internet.

Customer text is untrusted input. Treat prompt injection, malicious links,
secrets in text, oversized requests, and sensitive data as operational
security concerns. The optional provider is bounded and human-reviewed, but
these controls do not prove model safety or production readiness.

## Known classification limitations

The statistical classifier is trained from the frozen synthetic corpus, not a
representative production population. Mixed scripts, romanized Hinglish/
Banglish, ambiguous or underspecified messages, rare security language, and
urgency are known weak areas. Low-confidence predictions abstain to triage;
security policy may still escalate or require review independently of model
output. Classification metrics are not reply-quality, factuality, or customer
satisfaction metrics.

This public snapshot does not include private evaluation inputs, raw provider
outputs, model/runtime records, or internal acceptance evidence. Any local
measurements are diagnostic only and are not production claims.

## Uninstallation and data retention

Stop the server first. Back up or obtain approval before removing customer
records, audit history, reports, or correction evidence. A disposable local
environment can be removed with:

```powershell
Remove-Item -Recurse -Force .venv, .runtime -ErrorAction SilentlyContinue
Remove-Item -Force data/helpdesk.db -ErrorAction SilentlyContinue
```

Only delete `data/helpdesk.db` if its local records are disposable. Keep
approved manifests, aggregate evaluation results, failure metadata, and
approval records as required by the owner’s retention policy. Separately
remove any externally acquired model/runtime directory only under its own
license, retention, and credential policies. This source snapshot contains no
model, runtime, database, virtual environment, cache, credential, or private
customer data.

## Development checks

```powershell
uv lock --check
uv sync --python 3.12 --no-python-downloads --locked --dev
uv run --python 3.12 --no-python-downloads --locked pytest
uv run --python 3.12 --no-python-downloads --locked ruff check .
uv run --python 3.12 --no-python-downloads --locked ruff format --check .
```

## Contributing and support

Read [`CONTRIBUTING.md`](CONTRIBUTING.md) before changing the project.
Community expectations are in [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md);
reproducible project questions belong in the issue templates, and support
guidance is in [`SUPPORT.md`](SUPPORT.md). Report suspected vulnerabilities
