## What and why

<!-- One change per pull request. Say what it does and why it exists. -->

## Checklist

- [ ] A test fails before this change and passes after it (coverage stays at 100 %, line and branch).
- [ ] Every tool still only reads: each request to Atlas is a GET.
- [ ] The server still does not decide access: Atlas and its policy engine (Ranger) do, for the identity the request carries.
- [ ] No secret, token or address reaches a log line, an audit line, an error message or `--check`.
- [ ] Every new public name has a docstring; the documentation and `CHANGELOG.md` (*Unreleased*) are updated when behaviour changes.
- [ ] `ruff check`, `ruff format --check`, `mypy akko_mcp_atlas`, `pytest` are green locally.
- [ ] A change of the chart renders with every value set of `charts/akko-mcp-atlas/ci/` (`helm lint --strict`).
