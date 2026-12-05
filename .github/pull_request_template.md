## Summary

<!-- What changed, and why? -->

## Verification

- [ ] `uv run --python 3.12 --no-python-downloads --locked pytest`
- [ ] `uv run --python 3.12 --no-python-downloads --locked ruff check .`
- [ ] `uv run --python 3.12 --no-python-downloads --locked ruff format --check .`

## Safety and scope

- [ ] No credentials, customer data, databases, model/runtime artifacts,
      generated archives, or withheld/private evaluation inputs are included.
- [ ] Security, migration, configuration, retention, and deployment impacts
      are documented.
- [ ] Tests were added or updated for changed behavior.
- [ ] This change does not claim production readiness or unsupported model
      quality.

## Notes

<!-- Mention limitations, follow-up work, or intentionally omitted checks. -->
