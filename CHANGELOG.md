# Changelog

Every notable change to akko-mcp-atlas is written here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.2.0] - 2026-12-29

An agent now reads a schema, or several tables, in one call, finds the columns of Iceberg tables
that were missing, and filters its searches. Nineteen tools, eighteen of them exposed by default.

### Added

- `list_catalog_tables`: the tables of a Trino schema with their comments, owners and
  classifications, or the schemas of a catalog, in one call.
- `describe_catalog_tables`: several tables with their columns in one call, 20 tables and 500
  columns at most; it names those left for the next.
- `get_entities`: up to 50 entities by their GUIDs in one call; one that is missing or hidden does
  not hide the others.
- `get_catalog_overview`: how many entities the catalogue holds, by type and by classification, in
  one request.
- `search_entities` filters by `owner`, `label` and `modified_after`, and finds what is `missing` a
  description or an owner.
- `get_entity` and the tools that answer as it does tell the `parameters` of a table that say its
  format, size and last changes; the others are counted in `parameters_cut`.
- The instructions sent to MCP hosts tell an agent how to read the catalogue in few calls, with
  the tools the server exposes.
- `search_entities` takes `database`: the tables of a Hive database (a Trino schema), Iceberg ones
  included, or its columns, by one exact query.
- `ATLAS_CATALOG_TABLE_TYPES` (chart: `atlas.catalogTableTypes`): the table types each Trino catalog
  reads, so that `trino_names` no longer names an Iceberg table under a Hive catalog of the same
  cluster, nor the reverse. Unset, nothing changes.

### Security

- A `select` of `search_dsl` told attributes of entities the caller may not read, such as the columns of a
  forbidden table: Atlas and Ranger do not filter its rows. The server now checks the entity of each
  row, leaves out those the caller may not read and counts them in `not_readable`. `min`, `max`,
  `sum` and `groupby` are refused; `select count()` is served.
- `search_entities` and `search_dsl` no longer tell the name of an entity the caller may not read,
  which Atlas leaves in its answers: it is counted in `not_readable`.
- The UBI 9 image is built on `ubi9/python-312-minimal:9.9-1798043925`, which brings the fixed
  `sqlite-libs`, `shadow-utils` and `libxml2` (CVE-2026-154740, CVE-2026-154739 and
  CVE-2026-150246, high).

### Changed

- `describe_catalog_table` and `describe_catalog_tables` take `schema.table`, and
  `list_catalog_tables` a `schema` without a `catalog`: Hive and Iceberg tables come together, each named under the
  catalog that reads it. A catalog this server does not have is refused with the names of those it has.
- `get_relationship` is no longer exposed by default: no tool answers the GUID it needs.
  `MCP_TOOLS=get_relationship` (chart: `server.tools`) exposes it.
- `get_entity` and `get_entity_by_name` say in a `hint` that the `tables` of a `hive_db` may be a
  part of them: when Iceberg tables hang on a relationship of their own, Atlas answers the Hive ones only.
- `description` falls back to the comment of a Hive or Iceberg table or column, in searches and in
  entities. A search reads the missing comments together, 50 entities a request, so that an agent need not
  open each table; `get_entity` no longer repeats that comment among `attributes`.
- `search_dsl` shows the columns of a table asked by `qualifiedName`, which also finds those of an
  Iceberg table.

### Fixed

- `query` and `classification` together found nothing in `search_entities`, whatever the catalogue
  holds: Atlas's basic search fails to join them, on Atlas 2.1 and 2.3. They are now asked in DSL.
- `term` of `search_entities` filtered nothing: Atlas ignores it in a basic search sent by `GET`, and
  every entity of the type came back, or an error without a type. It is now read by the
  assignments of the term, on Atlas 2.1 and 2.3, and goes with every other filter.
- An account without the right to read the type definitions lost the columns of an Iceberg table
  in `describe_catalog_table`, `get_entity` and `get_entity_by_name`: they are found by their names.
  `get_catalog_overview` told it a catalogue of zero entity: it now says what is missing, and
  `list_types` too.
- An `owner` or a `query` with an apostrophe found nothing beside the other filters, since Atlas drops
  it from what it compares; a percent sign in a DSL query failed.
- The columns of an Iceberg table were missing, without a word, from `describe_catalog_table`,
  `get_entity` and `get_entity_by_name` when its type extends `hive_table`: such a type defines
  `columns` twice, and Atlas read the inherited relationship. The server reads the type's own; a
  table still without columns says in a `hint` that this is not a fact.
- `sales.*` in a DSL `like` also found `sales2` and `sales_old`: Atlas reads a dot as any character.
  The server now sends it as a dot, in the queries of an agent as in its own.
- A qualified name given as `query` (`finance.payments@primary`) matched the whole catalogue or
  nothing: the part from `@` is left out.
- A DSL query Atlas fails to run answered that no address of `ATLAS_URL` answered, and was sent
  to the next address: it now says that Atlas failed on the request, and how to write it.

## [0.1.0] - 2026-12-18

The first release: a read-only MCP server for Apache Atlas. An agent reads the catalogue under
the identity of the verified user, and Atlas, with its authorizer (Ranger), decides what that
user may see.

### Tools

- Fifteen read-only tools in seven groups (`MCP_TOOLSETS`): `search_entities` and `search_dsl`
  (`search`); `get_entity`, `get_entity_by_name`, `describe_catalog_table`,
  `get_entity_classifications` and `get_entity_audit` (`entity`); `get_lineage` (`lineage`);
  `list_glossaries`, `get_glossary` and `get_term` (`glossary`); `list_types` and `get_type`
  (`types`); `get_relationship` (`relationship`); `get_server_info` (`admin`). Each is annotated
  `readOnlyHint`, `idempotentHint`, not destructive, not open-world.
- `describe_catalog_table` reads a table by its Trino name, `catalog.schema.table`, or by
  `catalog` and `schema` with a bare table name, through `ATLAS_CLUSTERS` and
  `ATLAS_TABLE_TYPES` (Atlas type names, 8 at most), and answers the columns of a wide table by
  pages (`column_offset`, `next_column_offset`). Every table entity answers its `trino_names`,
  the names akko-mcp-trino uses. Its name differs from akko-mcp-trino's `describe_table`, so that
  an agent attached to both servers sees no two tools of one name.
- Long lists come by pages: `get_glossary`, `get_term` (assigned entities) and `list_types`
  (`offset`, `next_offset`); a `select` of `search_dsl` counts and pages its rows (`count`,
  `next_offset`), and a DSL query with its own `limit` or `offset` clause is refused;
  `list_glossaries` answers `count`. `get_glossary` asks Atlas for one page of terms and one of
  categories, sorted by name, and reads the glossary without its relations, so that a glossary
  of any size answers within `ATLAS_MAX_RESPONSE_BYTES`.
- A search lists the first 300 characters of each description; an entity's answer leaves out
  the relations `meanings` (the same as `terms`) and `ddlQueries`; the lineage keeps the nearest
  entities first when it is cut.
- Each argument of a tool has a description in its schema, and each tool's description says
  what it answers. A failure adds a `hint` where a next step helps, and so does a search that
  matched nothing or a type list cut without a filter. Tool schemas have no `anyOf`, and JSON
  answers are sent once, as text.
- Every error a tool answers is an MCP tool error (`isError: true`), as the MCP specification
  asks of a tool execution error (revision 2026-07-28,
  [Error Handling](https://modelcontextprotocol.io/specification/2026-07-28/server/tools#error-handling)).
  Its text is JSON with a `kind`: `busy`, `rate_limited` and `audit_unavailable` are refusals
  of the server before the tool runs; `not_found`, `permission`, `too_large`, `unavailable`,
  `invalid_argument`, `time_budget` and `other` are errors of the call itself. An error carries
  no `structuredContent`. One function makes every error, `akko_mcp_atlas.errors.tool_error`,
  for the built-in tools and the tools a plugin adds alike.
- Tool plugins (`akko_mcp_atlas.tools`) and extensions (`akko_mcp_atlas.extensions`);
  `Registrar.tool` takes `read_only`, `destructive` and `idempotent`, for tools that write.

### Identity

- Three identity modes (`ATLAS_IDENTITY_MODE`): `jwt` (default; the caller's verified token
  exchanged by RFC 8693 for a token a Knox gateway accepts, no account held by the server),
  `impersonation` (the server's Kerberos principal and keytab, `doAs=<caller>`), and `service`
  (one account, Basic, Knox token or Kerberos, only when named, with a warning to every host).
- JWT verification by JWKS, fail-closed, with the protected resource metadata (RFC 9728);
  `MCP_JWT_LEEWAY_SECONDS` is bounded to 0 to 300 seconds.
- In the `impersonation` mode the server starts only when Atlas honours its `doAs`: it asks
  `admin/session` with `doAs=<ATLAS_IMPERSONATION_CHECK_USER>` (chart:
  `atlas.impersonationCheckUser`, required in this mode and not the principal) and reads the
  user Atlas answers. A gateway in between that serves every request as another account refuses
  the start instead of granting every caller that account's rights unseen. `--check --strict`
  runs the same check. An Atlas that does not answer does not stop the start: the server starts
  not ready (`/ready`: `atlas_unreachable` while Atlas answers nothing, `atlas_doas_unchecked`
  while it answers without having served the check), and no call acts as its caller until Atlas
  has served the check, so a restart of Atlas never puts the pods in a crash loop. When the KDC
  refuses the server's own account (a keytab without the principal's current keys, a wrong
  principal, clocks apart), the server refuses to start and its reason points at
  `ATLAS_PRINCIPAL`, `ATLAS_KEYTAB` and the clocks.
- A refused account is held: after a 401 to the server's own account (Basic or a Knox token),
  nothing is sent with it for 60 seconds, then twice as long after each refusal up to 15
  minutes, or until its secret file changes, so that a wrong password cannot lock the account in
  the directory behind Atlas. Any answer that proves the account was authenticated releases it.
  Metric `mcp_atlas_account_held`.
- Secrets from files (`ATLAS_PASSWORD_FILE`, `ATLAS_KNOX_TOKEN_FILE`,
  `ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET_FILE`), read again on rotation; a secret file gone for a
  while (a mounted secret between two versions) keeps serving the last value, and its path never
  reaches an agent.
- In the `service` mode the `instructions` sent to MCP hosts do not name the account (the log
  and `--check` do), and the documentation advises leaving out `search_dsl` and
  `get_entity_audit` (`MCP_EXCLUDE_TOOLS`), and says why.

### Atlas client

- `GET` only. Several addresses for high availability; redirects followed only among them, a
  redirect whose path holds a `.` or `..` segment once decoded refused, the caller's `doAs` kept
  across a redirect; no cookie kept; environment proxies not read; a password or a Knox token
  over plain `http` through `ATLAS_PROXY` refused; `X-XSRF-HEADER` sent.
- Bodies read as a stream and capped (`ATLAS_MAX_RESPONSE_BYTES`, 4 MiB by default, 64 MiB at
  most). No retry on a 4xx; a 500 with an Atlas error code, or a request sent and not answered
  in time, is not sent again to another address. Only an Atlas error code of Atlas's own form
  (`ATLAS-404-00-005`) is read from an answer.
- Every request carries the call's request id as `X-Request-Id`, the one its audit line holds.
- SPNEGO with `pyspnego` (the `kerberos` extra), from a keytab, in threads of its own; the token
  goes with the first request, so each request is sent once.
- The type definitions and Atlas's version are kept 5 minutes for each Atlas user.

### Answers

- Validated and encoded arguments. Answers shaped, cleaned of invisible characters (DSL columns
  and cells, the fields of a type's attributes and the ends of lineage edges included), and
  bounded (`MCP_MAX_RESULT_BYTES`, `MCP_MAX_RELATIONS`, `MCP_TEXT_CHARS`) with `truncated` and
  `truncated_reason`. `MCP_MAX_RESULT_BYTES` holds for every answer: mappings of names keep 200
  entries, texts are cut at any depth and the largest fields dropped (each counted in
  `<field>_cut`, by its cleaned name), and an answer that cannot fit is a `too_large` error. A
  page cut to fit gives the `next_offset` where it was cut.
- A qualified name of up to 1024 characters (an HDFS or S3 path) is served.
- JSON nested past what the parser reads, and Atlas fields of an unexpected shape, answer an
  error or are ignored. The identity provider out of reach during a token exchange answers
  `unavailable`; a failure the server did not foresee answers `other` with its type only.

### Limits

- Rate limits per caller and per application, a bound on calls at once
  (`MCP_MAX_CONCURRENT_CALLS`) and on each caller's share
  (`MCP_MAX_CONCURRENT_CALLS_PER_CALLER`, 4 by default, audit reason `caller_busy`), a time
  budget per call, cancellation when the client leaves.
- A `busy` refusal carries `retry_after_seconds: 2`, like `rate_limited`: the text is
  `{"error", "kind", "hint", "retry_after_seconds"}` for every refusal of the limits.
- The chart's README documents each limit (value, variable, default, refusal, audit reason and
  metric), says that each one is per pod, and gives a sizing rule; the security guide puts the
  quota of the whole service in the gateway, keyed on the verified subject, with an Envoy 1.40
  example. `ci/production-values.yaml` sets every limit explicitly.

### Audit and operations

- One audit line per tool call and per refusal (format version 2), `server_start` and
  `server_stop` lines, and the JSON schema of a line (`docs/audit-schema-v2.json`). Every line
  carries `server` (`akko-mcp-atlas`); a `tool_call` line counts the requests sent to Atlas
  (`atlas_requests`) and names the GUID asked for before Atlas is asked.
- A tool call the MCP SDK answers without running a tool leaves a `refused` line too:
  `unknown_tool`, `invalid_arguments`, `cancelled`, each counted in
  `mcp_atlas_request_refusals_total{reason}`. A `refused` line of a tool call names its request
  as a `tool_call` line does (`mcp_client`, `identity_mode`, `protocol_version`, `rpc_id`,
  `mcp_session`, `trace_id`, `parent_span_id`, `trace_origin`, `token_id`).
- `X-Request-Id` and `traceparent` are taken only from a peer listed in `MCP_TRUSTED_PROXIES`;
  from any other peer the server generates the id.
- `config_sha256` covers the Atlas connection too (its addresses, `ATLAS_CLUSTERS`, the SHA-256
  of the CA bundle), never a password, a token or the proxy's address.
- `--check` and `--check --strict` (which see a wrong password: with an account, an active Atlas
  is also asked `admin/version`), `/health`, `/ready` (it counts only an answer that proves Atlas
  answers), Prometheus metrics (`mcp_atlas_failovers_total`,
  `mcp_atlas_token_exchanges_total{result}`, `mcp_atlas_tool_answers_truncated_total` among
  them), OpenTelemetry spans with `MCP_OTEL=on` (the `otel` extra), a clean stop on SIGTERM.
  `atlas unreachable` is logged at most once a minute, with the count of the failures between.
- The audit guide maps the fields of this server's line to those of akko-mcp-trino. The
  operations guide says when `/ready` stays ready while the tools fail (the `jwt` mode behind
  Knox, a service account Atlas refuses) and what to watch instead.

### Packaging

- Debian images (linux/amd64 and linux/arm64) and a UBI 9 image (linux/amd64), a Helm chart,
  signed releases (cosign without a key, SBOM, build provenance). The UBI 9 image is built on
  `ubi9/python-312-minimal:9.9-1797407934`, which brings `glibc-2.34-290.el9_9.3` and
  `expat-2.5.0-9.el9_9.11`; Grype (`--only-fixed --fail-on high`) finds nothing to fix in either
  image.
- A logo, at the head of the READMEs and the Docker Hub page, and given to the MCP Registry as
  the server's icon (`server.json`, `icons`).
- Documentation in English and French: a Knox topology made for API clients (never one with
  single sign-on), the address `atlas.proxyuser.<name>.hosts` must hold from Kubernetes, how to
  mirror a release into an internal registry and verify it without internet.
- CI with every step under `bash -eo pipefail`; a nightly watch that runs the live integration,
  audits the locks (pip-audit) and scans the images of the latest release with Grype.

### Tested

Only what ran against a real Atlas is listed as tested ([Compatibility](docs/en/compatibility.md)):

- the `service` mode, Basic, direct to Apache Atlas 2.3.0 (nightly) and to an Atlas 2.1 shipped
  in a Hadoop distribution (`integration/cluster/`: the tools, `/ready`, the held account, the
  limits, the audit against its schema);
- the `impersonation` mode, Kerberos and `doAs`, direct to a Kerberized Apache Atlas 2.3.0 and to
  a Kerberized Atlas 2.1 shipped in a Hadoop distribution (`integration/kerberos/`);
- the `jwt` mode (token exchange with Keycloak, a Knox topology that accepts a Bearer JWT) and
  the `service` mode (a Knox topology for API clients) through a Knox gateway in front of a
  Kerberized Atlas 2.1 (`integration/knox/`): one user reads, another is refused by Atlas, the
  audit names each, a `doAs` a client sends to Knox does not change whom Atlas serves, no token
  or secret reaches the logs;
- the chart on OpenShift 4.22 (SCC `restricted-v2`, UBI 9 image built in the project), with no
  Atlas to reach: the pod runs not as root, `/health` 200, `/ready` 503, the MCP port 401
  without a token.

### Not tested yet

- An Atlas reached from a real OpenShift cluster: the chart was proven on OpenShift with no Atlas
  to reach only.
- OpenTelemetry traces: the published images do not include the OpenTelemetry SDK (the `otel`
  extra), so `MCP_OTEL=on` needs an image built with it; the spans are covered by unit tests
  only, never sent to a running collector.
- Apache Atlas 2.2 and 2.4.
- The `impersonation` mode through Knox does not apply: Knox's API topologies take a password or
  a JWT, not SPNEGO, and replace the `doAs` a client sends.

[Unreleased]: https://github.com/AKKO-p/akko-mcp-atlas/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/AKKO-p/akko-mcp-atlas/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/AKKO-p/akko-mcp-atlas/releases/tag/v0.1.0
