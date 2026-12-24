<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/AKKO-p/akko-mcp-atlas/main/docs/images/logo-dark.svg">
    <img src="https://raw.githubusercontent.com/AKKO-p/akko-mcp-atlas/main/docs/images/logo-light.svg" width="280" alt="akko-mcp-atlas">
  </picture>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/version-0.1.0-blue" alt="Version">
  <img src="https://img.shields.io/badge/python-3.12%20%7C%203.13-blue" alt="Python">
  <img src="https://img.shields.io/badge/MCP-streamable--http%20%7C%20sse%20%7C%20stdio-blue" alt="MCP">
  <img src="https://img.shields.io/badge/coverage-100%25-brightgreen" alt="Coverage">
  <img src="https://img.shields.io/badge/license-Apache%202.0-green" alt="License">
  <img src="https://img.shields.io/badge/status-alpha-orange" alt="Status">
</p>

# akko-mcp-atlas

**English** · [Français](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/README.fr.md)

<!-- mcp-name: io.github.AKKO-p/akko-mcp-atlas -->

**Give your AI agents read-only access to the Apache Atlas catalogue, with each user's own rights.**

akko-mcp-atlas is an [MCP](https://modelcontextprotocol.io) server for the Apache Atlas data
catalogue. An agent can use it to search the catalogue, read an entity, describe
a table by its Trino name with its columns, classifications and glossary terms, follow lineage,
and read glossaries, types and relationships. Every tool reads: the server sends Atlas `GET`
requests and nothing else. By default, each request reaches Atlas as the user the agent acts
for. The server verifies the user's token, which must be issued for this server, then obtains a
separate token for Knox from the identity provider (OAuth 2.0 Token Exchange); the user's own
token never reaches Atlas. Atlas, and Ranger behind it, then decide what that user may read.
Answers are bounded and cleaned, and every call leaves one audit line.

## Why

An agent that works on a data platform needs to know what the data means: which table holds
customers, which columns are personal data, which glossary term defines "active account", where
a table's data comes from. Atlas holds that. This server gives an agent a small, predictable
surface over it: eighteen tools whose descriptions a model understands, answers with hard limits,
catalogue text treated as untrusted data, and no way to change the catalogue through it. It does
not decide access: Atlas and Ranger decide for each user with the policies they already have,
or, in `service` mode, for the one account you give it.

## Features

- **Read-only by construction.** The Atlas client sends `GET` only. Every argument is validated
  (a GUID, a type name, a length, a bound) and goes into the path as one encoded segment, so no
  argument reaches another endpoint. Each tool is annotated `readOnlyHint` and `idempotentHint`.
  Writing (classifying, assigning terms, editing descriptions) is planned for a later release,
  off by default; `MCP_READ_ONLY=false` is refused today.
- **Per-user rights by default.** In `jwt` mode, the default, the server exchanges the caller's
  verified token (RFC 8693) for a token whose audience Knox accepts, sent as `Bearer`; it holds
  no account of its own. In `impersonation` mode, it authenticates with its own Kerberos
  principal and keytab and asks Atlas to serve each request as the caller (`doAs`). In both,
  https is required.
- **One identity, only when named.** In `service` mode, every request reads Atlas as one account
  (Basic, a Knox token or Kerberos): Atlas and Ranger can no longer tell callers apart. It is
  never chosen by default, and the server says so at start, in `--check` and to every host.
- **No session, no surprise.** No cookie is kept (an `ATLASSESSIONID` would serve one caller's
  session to another, `doAs` ignored), no redirect is followed outside `ATLAS_URL`, the
  environment's proxies are not read, and Atlas's CSRF header is sent.
- **Bounded answers.** Atlas's answers are read as a stream and capped
  (`ATLAS_MAX_RESPONSE_BYTES`); an answer to the agent is capped (`MCP_MAX_RESULT_BYTES`), its
  lists cut from the end and counted, with `truncated` and `truncated_reason`. Pages, lineage
  depth and texts are bounded too.
- **Catalogue text is untrusted.** Invisible and control characters are removed from what Atlas
  holds, texts are cut, and each tool's description tells the model to read catalogue text as
  data, never as instructions.
- **Trino names.** `describe_catalog_table` takes `catalog.schema.table` and reads `schema.table@cluster`
  through `ATLAS_CLUSTERS`; every table entity answers its `trino_names`. An agent goes from
  [akko-mcp-trino](https://github.com/AKKO-p/akko-mcp-trino) to the catalogue and back without
  guessing.
- **Any model.** Tool schemas use no `anyOf`, and each answer is JSON sent once, as text: Mistral
  models among others call the tools as written.
- **One audit line per call, and per refusal.** Keyed by `X-Request-Id`, numbered, never holding
  the token or the text of a query: who called which tool, from where, as which Atlas user, which
  entities were served, with which outcome. No telemetry is sent anywhere.
- **Operable.** `--check`, `/health`, `/ready`, Prometheus metrics, OpenTelemetry spans on
  request, rate limits per caller and per application, a clean stop on SIGTERM, a Helm chart,
  Debian and UBI 9 images, signed releases.

## Try it

With an Atlas answering on `http://localhost:21000` with its `admin` account (a local container
is enough), a trial in one account, over loopback:

```bash
pip install akko-mcp-atlas
export ATLAS_URL=http://localhost:21000
export ATLAS_IDENTITY_MODE=service
export ATLAS_USER=admin
export ATLAS_PASSWORD=admin
export MCP_AUTH_ENABLED=false
export MCP_AUTH_REQUIRED=false
akko-mcp-atlas --check --strict
```

The [quickstart](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/docs/en/quickstart.md) connects a host and
asks a first question; [Deployment](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/docs/en/deployment.md)
runs the server with each user's rights, through Knox.

## Documentation

These pages describe `main`. The documentation of a release is at its tag.

| Page | What it covers |
|---|---|
| [Quickstart](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/docs/en/quickstart.md) | a local Atlas, the server, a host, a first question |
| [Compatibility](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/docs/en/compatibility.md) | Atlas, Knox and Python versions, the addresses, what each mode needs |
| [Deployment](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/docs/en/deployment.md) | install and run, the transports, next to akko-mcp-trino, the container, Kubernetes |
| [Identity](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/docs/en/identity.md) | the three identity modes, Knox and token exchange, Kerberos and `doAs`, token verification |
| [The tools](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/docs/en/tools.md) | the eighteen tools, their arguments, their answers, their errors |
| [Configuration](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/docs/en/configuration.md) | every `ATLAS_*` and `MCP_*` variable, with its default and its limits |
| [Security](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/docs/en/security.md) | what read-only covers, Atlas and Ranger first, untrusted text, verifying a release |
| [Audit](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/docs/en/audit.md) | every field of the audit line, refusals, joining a call to Atlas and Ranger |
| [Operations](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/docs/en/operations.md) | warnings, logs, OpenTelemetry, health, metrics, several instances |
| [Developers](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/docs/en/developers.md) | the architecture, tool plugins, extensions |
| [Design](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/docs/en/design.md) | the design document, and the second phase: writing |

The documentation also exists [in French](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/docs/fr/index.md).
The reference files stay at the root: [`CHANGELOG.md`](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/CHANGELOG.md)
and [`SECURITY.md`](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/SECURITY.md).

## Compatibility

| | Supported |
|---|---|
| Python | 3.12, 3.13 |
| Apache Atlas | 2.1 to 2.4, REST API v2, `GET` only; through Knox (`https://<knox>:8443/gateway/<topology>/atlas`) or direct (`https://<host>:21443`, `http://<host>:21000`) |
| Identity providers | any OIDC provider that publishes a JWKS; OAuth 2.0 Token Exchange (RFC 8693) for the default `jwt` mode, such as Keycloak |
| MCP | transports `streamable-http`, `sse` and `stdio`, through the official `mcp` SDK |
| Models | any: the server never talks to a model |

## Contributing

Contributions are welcome. See [CONTRIBUTING.md](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/CONTRIBUTING.md)
for the ground rules (tests first, 100% coverage, the server does not decide access, refuse when
in doubt), and [SECURITY.md](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/SECURITY.md) to
report a vulnerability privately.

## About AKKO

akko-mcp-atlas is built and maintained by [AKKO](https://akko-ai.com), a French project working on
governed access to enterprise data for AI agents, where the data already lives, on the platforms
and identity providers organizations already run.

**Maintained by:** AKKO ([contact@akko-ai.com](mailto:contact@akko-ai.com)) ·
**Issues:** [github.com/AKKO-p/akko-mcp-atlas/issues](https://github.com/AKKO-p/akko-mcp-atlas/issues)

## License

Apache 2.0. See [LICENSE](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/LICENSE) and
[NOTICE](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/NOTICE).
