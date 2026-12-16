# Changelog

Every notable change to akko-mcp-atlas is written here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Changed

- `describe_table` is renamed `describe_catalog_table`, so that an agent attached to this server
  and to akko-mcp-trino sees no two tools of one name.
- A `select` of `search_dsl` counts and pages its rows (`count`, `next_offset`); `list_glossaries`
  answers `count`.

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
- The examples name the Atlas cluster `primary` (Apache Atlas's default).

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
