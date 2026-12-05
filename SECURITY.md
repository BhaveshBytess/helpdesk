# Security policy

Helpdesk is a local/research release candidate and is not approved for
production or public-internet deployment. The documented controls do not
constitute a production security review.

## Reporting a vulnerability

Please do **not** disclose a suspected vulnerability in a public issue. Use a
private GitHub security advisory if it is enabled for the repository, or
contact the repository owner through a private GitHub message. Include:

- the affected revision or tag;
- a concise reproduction;
- impact and any required configuration;
- logs or screenshots only after removing credentials, customer text, and
  other sensitive data.

Allow time for acknowledgement and remediation before public disclosure.

## Scope reminders

- Treat customer text and provider output as untrusted input.
- Never include API keys, passwords, database files, model files, or private
  evaluation inputs in an issue, pull request, or diagnostic archive.
- Keep default use on loopback. Review TLS, proxy trust, session secrets,
  authorization, tenant isolation, backups, rate limits, logging, and data
  retention before any shared deployment.
