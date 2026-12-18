# Changelog

Every notable change to akko-mcp-atlas is written here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Tests

- `integration/knox/` runs the server through a Knox gateway in front of an Atlas 2.1 shipped in
  a Hadoop distribution, Kerberized, on the Kubernetes cluster that runs them: a disposable
  Keycloak with two realms, five servers (`jwt`, `service`, a wrong password, an account Atlas
  refuses, a wrong CA) and checks in three phases (Atlas running, stopped behind Knox, started
  again). It proves the `jwt` mode through a JWT topology and the `service` mode through a Basic
  topology, each failure with its `/ready` code, the audit of each caller, that a `doAs` a client
  sends to Knox does not change whom Atlas serves, and that no token or secret reaches the logs.
  The compatibility guide lists both modes as tested through Knox, and says why the
  `impersonation` mode does not apply through it.

### Documentation

- The operations guide says when `/ready` stays ready while the tools fail (the `jwt` mode behind
  Knox, a service account Atlas refuses) and what to watch instead: `mcp_atlas_requests_total`
  by `outcome`, `mcp_atlas_tool_calls_total{outcome="error"}`, and the audit `error` of each call.

### Changed (tool errors)

- Every error a tool answers is an MCP tool error (`isError: true`), as the MCP specification
  asks of a tool execution error ("reported in tool results with `isError: true`", revision
  2026-07-28, [Error Handling](https://modelcontextprotocol.io/specification/2026-07-28/server/tools#error-handling)):
  an error Atlas answered (`not_found`, `permission`, `too_large`, `unavailable`), an argument
  the server refused (`invalid_argument`), a call past its budget (`time_budget`), for a
  built-in tool and a tool a plugin adds alike. Only the refusals of the gate (`busy`,
  `rate_limited`, `audit_unavailable`) carried it before. The text is the same JSON, with the
  same `kind`; an error carries no `structuredContent`, even from a tool that declares an output
  schema. One function makes every error, `akko_mcp_atlas.errors.tool_error`. The audit line,
  the metrics and the span of such a call do not change. akko-mcp-trino does the same.
- A client that reads the JSON of the error without looking at `isError` is not affected. A
  client that took `isError: true` to mean "the server refused the call before running it" must
  read `kind`: `busy`, `rate_limited` and `audit_unavailable` are those refusals, every other
  kind is an error of the call itself.

### Documentation (audit)

- Over streamable HTTP without a session (`MCP_STATELESS_HTTP=true`, the default),
  `mcp_session` is empty on the `refused` line of a tool call too, and so is `mcp_client` for a
  client of the 2025-11-25 revision ([Audit](docs/en/audit.md#a-refused-request)).

### Fixed (impersonation check)

- When the KDC refuses the server's own Kerberos account (a keytab without the principal's
  current keys, a wrong principal, clocks apart), the server still refuses to start, but its
  reason now says so and points at `ATLAS_PRINCIPAL`, `ATLAS_KEYTAB` and the clocks. It pointed at
  the proxy-user rule, as for a `403` of Atlas, though Atlas was never asked. The refusal is a
  `KerberosRefused`, a kind of `AtlasRefused`: the tools answer `permission` as before.
- The identity and operations guides say what `/ready` answers while Atlas is silent in the
  `impersonation` mode: `atlas_unreachable` while Atlas answers nothing at all, and
  `atlas_doas_unchecked` while it answers without having served the check. They said
  `atlas_doas_unchecked` for both.

### Added (tests against a running Atlas)

- `integration/cluster/run.sh` checks the server in the `service` mode against an Atlas you
  run (`ATLAS_TARGET`, `ATLAS_USER`, `ATLAS_PASSWORD_FILE`): the tools, `/ready`, the account
  held after a `401` and released at once when its secret file changes (no request reaches Atlas
  meanwhile), the limits per caller (`caller_busy`) and per pod (`busy`), with
  `retry_after_seconds: 2`, each audit line against `docs/audit-schema-v2.json`, the refusals
  `unknown_tool` and `invalid_arguments` with their `rpc_id`, session, client, token and trace,
  `X-Request-Id` kept only from a trusted proxy and sent to Atlas, and no secret in any log.
- `integration/kerberos/run.sh` checks the `impersonation` mode against a Kerberized Atlas it
  starts with a KDC of its own (Apache Atlas 2.3.0 by default, another image by `ATLAS_IMAGE`):
  `doAs` honoured, each caller served as themself; no start when `doAs` is not honoured or the
  KDC refuses the keytab; up and not ready while Atlas is silent, ready once it answers.
- `integration/helm/openshift.sh` builds the UBI 9 image in an OpenShift project (BuildConfig,
  Docker strategy, from the wheelhouse), installs the chart in the `service` mode with its
  defaults, and checks the SCC `restricted-v2`, a uid other than root, a read-only root
  filesystem, `/health` 200, and fail-closed with nothing to reach: `/ready` 503
  `atlas_unreachable`, the MCP port 401 without a token, no restart.
- The compatibility page lists what they proved: the first against an Atlas 2.1 shipped in a
  Hadoop distribution, the second against it and against Apache Atlas 2.3.0.

### Changed (call limits)

- A `busy` refusal, past `MCP_MAX_CONCURRENT_CALLS` or past the caller's share
  (`MCP_MAX_CONCURRENT_CALLS_PER_CALLER`, audit reason `caller_busy`), now carries
  `retry_after_seconds: 2`, like `rate_limited` already did, and its `hint` says so. The error's
  text is `{"error", "kind", "hint", "retry_after_seconds"}` for every refusal of the limits. A
  slot frees when a call in flight ends, which is not known in advance: the server asks for a
  short fixed pause, and an agent adds jitter and waits longer on a second refusal. An agent that
  parsed the hint's old text (`Call again in a few seconds.`) reads the new one.
- The chart's README documents each call limit (value, variable, default, the refusal, its audit
  reason and metric), says that each one is per pod, and gives a sizing rule; the security guide
  explains why the server keeps its limits in memory and puts the quota of the whole service in
  the gateway, keyed on the verified subject, with an Envoy 1.40 example.
  `ci/production-values.yaml` sets every call limit explicitly.

### Audit

- `X-Request-Id` is taken only from a peer listed in `MCP_TRUSTED_PROXIES`, the rule
  `traceparent` already followed; from any other peer the server generates the id. The id goes
  into the audit line and now to Atlas: a client that is no trusted proxy never chooses it.
  Behind a gateway that sets the header, list the gateway in `MCP_TRUSTED_PROXIES` to keep its
  id.
- A tool call the MCP SDK answers without running a tool of this server now leaves its audit
  line too: a `refused` line, `unknown_tool` for a name the server does not serve (a tool left
  out by `MCP_TOOLS` or `MCP_EXCLUDE_TOOLS` included), `invalid_arguments` for arguments the
  tool's input schema refuses, `cancelled` for a call cancelled before its tool ran. Until now
  such a call left no line and no metric, so a probe of tool names or argument shapes left no
  trace. Each one counts in `mcp_atlas_request_refusals_total{reason}`.
- A `refused` line of a tool call (the server's limits, and the reasons above) now names its
  request as a `tool_call` line does: `mcp_client`, `identity_mode`, `protocol_version`,
  `rpc_id`, `mcp_session`, `trace_id`, `parent_span_id`, `trace_origin` and `token_id`, so that a
  refusal joins the client's trace and JSON-RPC id. The line that counts refusals names none of
  them. The schema requires them on a refused line that names a `tool`, and declares `tool` at
  most 128 characters.
- Every request to Atlas carries the call's request id as `X-Request-Id`, the one its audit line
  holds: a proxy in front of Atlas that logs the header joins its log to the line.
- The audit guide says what `atlas_user` is in the `jwt` mode (the caller's subject, whose token
  was exchanged; Atlas reads the user from the exchanged token) and that Atlas, Ranger and Knox
  see the server's address, never the caller's.

### Security (impersonation)

- In the `impersonation` mode the server starts only when Atlas honours its `doAs`: it asks
  `admin/session` with `doAs=<ATLAS_IMPERSONATION_CHECK_USER>` and reads the user Atlas answers.
  A Knox topology in between, which serves every request as another account, refuses the start
  instead of granting every caller that account's rights unseen. `--check --strict` runs the same
  check. An Atlas that does not answer (a restart, an outage) does not stop the start: the
  server starts not ready (`/ready`: `atlas_unreachable`, then `atlas_doas_unchecked`), and no
  call acts as its caller until Atlas has served the check, so a restart of Atlas never puts the pods in a crash loop.
  `ATLAS_IMPERSONATION_CHECK_USER` (chart: `atlas.impersonationCheckUser`) is required in this
  mode and must not be the principal.

### CI

- The nightly watch also audits the locks of `main` (`scripts/audit.sh`, pip-audit, the same
  script as CI) and scans the Debian and UBI 9 images of the latest release with Grype 0.122.1,
  pinned by SHA-256 (high and critical, with a fix); it pulls them with the run's read-only
  token, so private images are scanned too. Any failure of the night, integration included,
  goes in one open issue labelled `watch`.
- Every workflow runs its steps with `bash -eo pipefail`: a failure fails its step even when its
  output goes through a pipe.

### Added

- The project has a logo. It heads the READMEs, the Docker Hub page and the index of the
  documentation, in its light or dark version after the reader's theme, and `server.json` gives
  it to the MCP Registry as the server's icon (`icons`, PNG and SVG). The files are in
  `docs/images/`.
- `describe_catalog_table` also takes `catalog` and `schema` with a bare table name, and answers
  the columns of a wide table by pages (`column_offset`, `next_column_offset`).
- `get_glossary`, `get_term` (assigned entities) and `list_types` answer their long lists by
  pages (`offset`, `next_offset`).
- Each argument of a tool has a description in its schema, and each tool's description says
  what it answers; a failure adds a `hint` where a next step helps, and so does a search that
  matched nothing or a type list cut without a filter.
- The audit line counts the requests sent to Atlas for the call (`atlas_requests`), and names
  the GUID asked for before Atlas is asked, so that a refused read still names its target.
- Metrics: `mcp_atlas_failovers_total`, `mcp_atlas_token_exchanges_total{result}`,
  `mcp_atlas_tool_answers_truncated_total{tool,reason}`.
- `ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET_FILE` is read again when the file is rotated.
- The type definitions and Atlas's version are kept 5 minutes for each Atlas user.
- `Registrar.tool` takes `read_only`, `destructive` and `idempotent`, for tools that write.
- A refused account is held: after a 401 to the server's own account (Basic or a Knox token),
  nothing is sent with it for 60 seconds, then twice as long after each refusal up to 15 minutes,
  or until its secret file changes, so that a wrong password cannot lock the account in the
  directory behind Atlas. Any answer that proves the account was authenticated (a 2xx, or a 4xx
  other than 401 and 407, such as a 403 to the trial) releases it. Metric
  `mcp_atlas_account_held`.
- Every audit line carries `server` (`akko-mcp-atlas`), so that a store that keeps the trails of
  several MCP servers tells them apart; `docs/audit-schema-v2.json` declares it, required. The
  audit guide maps the fields of this server's line to those of akko-mcp-trino, and says why
  the W3C trace is what joins them.
- The documentation advises leaving out `search_dsl` and `get_entity_audit` in the `service`
  mode (`MCP_EXCLUDE_TOOLS`), and says why.

### Changed

- `describe_table` is renamed `describe_catalog_table`, so that an agent attached to this server
  and to akko-mcp-trino sees no two tools of one name.
- A `select` of `search_dsl` counts and pages its rows (`count`, `next_offset`); `list_glossaries`
  answers `count`.
- `ATLAS_MAX_RESPONSE_BYTES` defaults to 4 MiB (was 16 MiB) and stops at 64 MiB.
- `MCP_MAX_CONCURRENT_CALLS_PER_CALLER` defaults to 4 (was 0, no limit): one agent that fans out
  its calls no longer takes every slot of a pod.
- A 500 with an Atlas error code (`ATLAS-500-…`) is no longer sent to another address of
  `ATLAS_URL`: Atlas failed on the request, and another address would run it again.
- `get_glossary` asks Atlas for one page of terms and one of categories
  (`/v2/glossary/{guid}/terms/headers`, `.../categories/headers`), sorted by name, and reads the
  glossary itself as an entity without its relations: a glossary of any size answers within
  `ATLAS_MAX_RESPONSE_BYTES`. `terms_cut` and `categories_cut` are gone: Atlas does not say how
  many are left.
- A request to Atlas sent and not answered in time is not sent again to another address.
- Kerberos sends its token with the first request: each request is sent once.
- A DSL query with a `limit` or `offset` clause is refused: the page is given by the arguments.
- A search lists the first 300 characters of each description.
- An entity's answer leaves out the relations `meanings` (the same as `terms`) and `ddlQueries`.
- The lineage keeps the nearest entities first when it is cut.
- `atlas unreachable` is logged at most once a minute, with the count of the failures between.
- `AtlasClient.get` requires `credentials`.
- `config_sha256` covers the Atlas connection too: its addresses, `ATLAS_CLUSTERS`, the SHA-256
  of the CA bundle and its other settings, never the password, the token or the proxy's address.
- The `instructions` sent to MCP hosts in the `service` mode no longer name the account; the log
  and `--check` still do.

### Fixed

- `MCP_MAX_RESULT_BYTES` now holds for every answer: mappings of names keep 200 entries, texts are
  cut at any depth and the largest fields dropped (each counted in `<field>_cut`), and an answer
  that cannot fit is a `too_large` error.
- A page cut to fit its byte bound gives the `next_offset` where it was cut; items were skipped.
- The columns and cells of a DSL `select`, the fields of a type's attributes and the ends of
  lineage edges are cleaned of hidden characters and bounded like any catalogue text.
- `cut` names a field by its cleaned name, never the raw key Atlas sent.
- A qualified name of up to 1024 characters (an HDFS or S3 path) is served; it was dropped past
  256.
- The identity provider out of reach or silent during a token exchange answers `unavailable`;
  any failure the server did not foresee answers `other` with its type only. Both crashed the
  call.
- JSON nested past what the parser reads, and Atlas fields of an unexpected shape, answer an
  error or are ignored instead of crashing the call.
- A secret file gone for a while (a mounted secret between two versions) keeps serving the last
  value; its path never reaches an agent.
- Only an Atlas error code of Atlas's own form (`ATLAS-404-00-005`) is read from an answer.
- `/ready` counts only an answer that serves as proof that Atlas answers: a refused account no
  longer keeps it green.
- `/ready` and `--check --strict` see a wrong password: with an account, an active Atlas is also
  asked `admin/version`, which needs credentials where `admin/status` may answer anyone.
  `--check` says which settings to look at.
- The examples name the Atlas cluster `primary` (Apache Atlas's default).
- A password or a Knox token over plain `http` through `ATLAS_PROXY` is refused, even to a
  loopback address.
- A redirect whose location has its own query keeps the caller's `doAs`.
- The labels, header classifications and lists of a type definition are bounded.
- A redirect whose path holds a `.` or `..` segment once decoded (`%2e%2e`) is refused: behind
  Knox it could reach a path outside the topology while seeming to stay under `ATLAS_URL`.
- `MCP_JWT_LEEWAY_SECONDS` is bounded to 0 to 300 seconds.
- `ATLAS_TABLE_TYPES` must name Atlas type names, 8 at most: `describe_catalog_table` asks
  Atlas once for each.
- The documentation lists as tested only what ran against a real Atlas, says to use a Knox
  topology made for API clients (never one with single sign-on), says which address
  `atlas.proxyuser.<name>.hosts` must hold from Kubernetes, and shows how to mirror a release into an internal registry and verify it without internet. The
  design notes no longer compare the server with another project.

### Security

- The UBI 9 image is built on `ubi9/python-312-minimal:9.9-1797407934` (build stage
  `ubi9/python-312:1-1797267368`), which brings `glibc-2.34-290.el9_9.3` and
  `expat-2.5.0-9.el9_9.11`; the build checks both versions with `rpm -q`. Grype
  (`--only-fixed --fail-on high`) finds nothing to fix in either image.

## [0.1.0] - 2026-12-16

The first release: a read-only MCP server for Apache Atlas.

### Added

- Fifteen read-only tools in seven groups (`MCP_TOOLSETS`): `search_entities` and `search_dsl`
  (`search`); `get_entity`, `get_entity_by_name`, `describe_catalog_table`,
  `get_entity_classifications` and `get_entity_audit` (`entity`); `get_lineage` (`lineage`);
  `list_glossaries`, `get_glossary` and `get_term` (`glossary`); `list_types` and `get_type`
  (`types`); `get_relationship` (`relationship`); `get_server_info` (`admin`). Each is annotated
  `readOnlyHint`, `idempotentHint`, not destructive, not open-world.
- `describe_catalog_table` reads a table by its Trino name, `catalog.schema.table`, through
  `ATLAS_CLUSTERS` and `ATLAS_TABLE_TYPES`; every table entity answers its `trino_names`, the
  names akko-mcp-trino uses.
- Three identity modes (`ATLAS_IDENTITY_MODE`): `jwt` (default; the caller's verified token
  exchanged by RFC 8693 for a token Knox accepts, no account held by the server), `impersonation`
  (the server's Kerberos principal and keytab, `doAs=<caller>`), and `service` (one account,
  Basic, Knox token or Kerberos, only when named, with a warning to every host).
- An Atlas client that sends `GET` only: several addresses for high availability, redirects
  followed only among them, no cookie kept, environment proxies not read, `X-XSRF-HEADER` sent,
  bodies read as a stream and capped (`ATLAS_MAX_RESPONSE_BYTES`), no retry on 4xx, Atlas error
  codes recognised.
- SPNEGO with `pyspnego` (the `kerberos` extra), from a keytab, in threads of its own.
- Secrets from files (`ATLAS_PASSWORD_FILE`, `ATLAS_KNOX_TOKEN_FILE`), read again on rotation.
- Validated and encoded arguments; answers shaped, cleaned of invisible characters, and bounded
  (`MCP_MAX_RESULT_BYTES`, `MCP_MAX_RELATIONS`, `MCP_TEXT_CHARS`) with `truncated` and
  `truncated_reason`; tool schemas without `anyOf`, and JSON answers sent once, as text.
- JWT verification by JWKS, fail-closed, with the protected resource metadata (RFC 9728).
- Rate limits per caller and per application, a bound on calls at once, a time budget per call,
  cancellation when the client leaves.
- One audit line per tool call and per refusal (format version 2), `server_start` and
  `server_stop` lines, and the JSON schema of a line (`docs/audit-schema-v2.json`).
- `--check` and `--check --strict`, `/health`, `/ready`, Prometheus metrics, OpenTelemetry spans
  with `MCP_OTEL=on` (the `otel` extra), a clean stop on SIGTERM.
- Tool plugins (`akko_mcp_atlas.tools`) and extensions (`akko_mcp_atlas.extensions`).
- Debian and UBI 9 images, a Helm chart, signed releases (cosign, SBOM, provenance).
- Documentation in English and French.

[Unreleased]: https://github.com/AKKO-p/akko-mcp-atlas/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/AKKO-p/akko-mcp-atlas/releases/tag/v0.1.0
