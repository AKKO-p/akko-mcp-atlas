# Design of akko-mcp-atlas

**English** · [Français](../fr/conception.md)

This page translates the design document, written in French
([`conception.md`](../fr/conception.md)). Where version 0.1.0 reads differently, the reference
pages ([The tools](tools.md), [Audit](audit.md), [Operations](operations.md)) describe the code.
The document is the starting point of the project:

- what akko-mcp-trino offers, its providers in particular;
- what is taken from each source;
- the architecture chosen for version 0.1.0, read-only.

Writing will come in a second phase (see the last section).

## 1. What akko-mcp-trino offers

akko-mcp-trino (0.10.2, Apache-2.0) is a read-only MCP server for Trino. It is built on the
official MCP SDK (`mcp` 2.x), Starlette and uvicorn.

Its core is generic. The modules that do not touch Trino are:

| Module | Role |
|---|---|
| `auth` | JWT verification by JWKS: signature, `iss`, `aud`, `exp`. Fail-closed. Key cache, one read at a time, bounded in time. |
| `identity` | The verified caller and their token, in per-request ContextVars. |
| `audit` | One JSON line per call and per refusal. Keyed by `X-Request-Id`. Neither token nor query text. Numbered (`instance`, `seq`) and bounded to 15,000 bytes. |
| `middleware` | Pure ASGI middleware: request id, client address (trusted proxies), identity guard, audited refusals. |
| `execution` | `CallGate`: rate limits per caller and per application, bound on simultaneous calls (`busy` refusal), time budget, cancellation when the client leaves. |
| `metrics`, `health` | Prometheus `/metrics`, `/health`, `/ready` with a cache. |
| `http_limits`, `shutdown` | Header and body timeouts, 413, clean stop on SIGTERM. |
| `logs`, `log_writer` | Text or JSON logs; an audit that never blocks the loop and that `MCP_AUDIT_REQUIRED` can require. |
| `spans`, `otel` | OpenTelemetry spans of the server only (`MCP_OTEL=on`). |
| `bounded_http`, `token_exchange` | Exchanges with the identity provider bounded in time and size; RFC 8693 Token Exchange with a cache and deduplication. |
| `lifecycle` | `server_start` and `server_stop` lines, with the SHA-256 fingerprint of the configuration, without secrets. |
| `extensions`, `plugins` | Extension points by entry points: an extension may refuse, never widen. |

### 1.1 The providers

akko-mcp-trino defines a `ContextProvider` protocol (`akko_mcp_trino.context`). It adds business
metadata to the answers of `describe_table`, `describe_schema` and `search_columns`:
descriptions, glossary terms, classifications, properties and owner. Two implementations exist.

**`file`** is in the core. It reads a local JSON or YAML file of descriptions per table and per
column, read again on SIGHUP. It is useful to start without a catalogue. Nothing in it is
reusable for Atlas.

**`atlas`** is the `akko-mcp-trino-atlas` package, published with the core. It is the richest
base for our project:

- **HTTP client (`client.py`).**
  - Several `ATLAS_URL` addresses for high availability, with failover. A silent address is set
    aside and reported once, by its position only.
  - Redirects are followed only between these addresses.
  - 401 or 403: immediate refusal, without retry, so as never to lock the account.
  - 5xx or transport error: move to the next address.
  - Body read as a stream and bounded after decompression (`ATLAS_MAX_RESPONSE_BYTES`), gzip and
    deflate only.
  - Atlas's "does not exist" codes are recognised (`ATLAS-404-00-005`, `-009`,
    `ATLAS-400-00-014`), as are the objects refused to the account (`ATLAS-403-00-001`).
  - `trust_env=False`, `X-XSRF-HEADER` sent, no secret or address in error messages.
- **Kerberos (`spnego.py`).** SPNEGO through pyspnego, keytab loaded into a `MEMORY:` cache,
  negotiations in dedicated threads, an unreachable KDC told apart from a refusal.
- **Settings (`settings.py`).**
  - Validation that fails at start without ever quoting a secret.
  - Secrets in `_FILE`, read again on rotation.
  - Refusal to start with a password or a Knox token over http.
- **Trino to Atlas mapping (`provider.py`).** `catalog.schema.table` maps to
  `schema.table@<cluster>` through `ATLAS_CLUSTERS` and `ATLAS_TABLE_TYPES`. Entities and
  relationships that are not `ACTIVE` are ignored.
- **Tests.**
  - Replay of anonymised recordings of Atlas 2.1 and 2.4.
  - Fake SPNEGO.
  - Contract tests.

### 1.2 The modules (extensions)

| Module | Role | For Atlas |
|---|---|---|
| `token-policy` | Requires scopes or roles of the token, per tool. | Useful; planned for 0.2. |
| `fingerprint-audit` | Adds a fingerprint of the token to the audit. | Easy to port; 0.2. |
| `trino-tags` | Trino client tags. | Not applicable. |

## 2. Coverage and safety rules

What an agent needs from a catalogue sets the coverage:

- **tools:** basic and DSL search, entity by GUID or by unique attribute, lineage, glossaries
  and terms, types, relationships, entity audit, server version;
- **the questions an agent asks:** find a table by its name, read its description, its columns,
  its classifications, its terms and its lineage.

Each rule below answers a fault that a catalogue server reached by agents must not have:

| Rule | How akko-mcp-atlas holds it |
|---|---|
| No value climbs out of its path | GUID validated by a regular expression; every segment encoded with `quote(safe="")` |
| No parameter is injected through a value | Strict validation, parameters passed through `params=` only |
| A refusal is never sent again | No retry on 4xx; address failover on 5xx or transport only |
| Nothing writes | Read-only; `readOnlyHint`, `idempotentHint` and `openWorldHint` on every tool |
| No secret reaches a log | Secrets in `_FILE`, never logged nor in the audit, configuration fingerprint without secrets |
| Everything is observed | Audit, Prometheus, `/health`, `/ready`, OpenTelemetry |
| Parallel calls are not serialised | Asynchronous httpx, `ATLAS_MAX_CONCURRENT_REQUESTS` bound |
| Every list and answer is bounded | Configurable bounds and an answer capped in bytes with `truncated_reason` |
| Every answer has a tested shape | Structured outputs tested against Atlas 2.1 and 2.3 |
| Every model can call the tools | Simple parameters (strings, integers, enumerations), without `anyOf` |

## 3. Architecture of akko-mcp-atlas 0.1.0

```
MCP client ── HTTP (streamable-http, sse) or stdio
   │
   ▼
ASGI middleware: request id, IP, JWT guard (JWKS), HTTP limits, audit of refusals
   │
   ▼
CallGate: rate per caller and per client, slots (busy), budget, cancellation
   │
   ▼
tools (read-only) ── bounded and cleaned shaping
   │
   ▼
AtlasClient: HA addresses, failover, bounded body, Atlas codes
   │   identity per call:
   │     jwt           → Bearer <token exchanged by RFC 8693>  (Knox JWTProvider)
   │     impersonation → SPNEGO of the server's account + doAs=<verified subject>
   │     service       → Basic, Knox token or Kerberos (one account)
   ▼
Apache Atlas (direct or through Knox)
```

### 3.1 Identity (`ATLAS_IDENTITY_MODE`)

**`jwt` (default).**

- The caller's token, issued for this server, is exchanged at the identity provider (RFC 8693)
  for a token whose audience is Knox.
- Knox (the topology's `JWTProvider`) verifies this token, then Atlas and Ranger decide for this
  user.
- The caller's token is never sent on directly (*no token passthrough*).
- A token accepted by Knox cannot open this server: the audience is refused at start if they
  overlap.

**`impersonation`.**

- The server authenticates with Kerberos using its keytab and adds `doAs=<verified subject>`.
- Atlas allows it through `atlas.proxyuser.<account>.hosts|users|groups`, as Knox does.
- The name comes from the verified token (`MCP_JWT_USER_CLAIM`), never from a tool argument. It
  must match `[A-Za-z0-9._@-]`, otherwise the call is refused.

**`service`, only when named.**

- One account: `ATLAS_AUTH=basic|knox|kerberos`.
- A warning is given at start, in `--check` and to MCP hosts.

**Cookies.** No `ATLASSESSIONID` session cookie is kept. A session opened for one user must never
serve another: Atlas takes the user from the session and would ignore `doAs`.

### 3.2 Tools (read-only)

| Group (`MCP_TOOLSETS`) | Tools |
|---|---|
| `search` | `search_entities` (basic search: type, text, classification, term, pagination; owner, label, date of change, what is missing), `search_dsl` (DSL bounded in length), `get_catalog_overview` (counts) |
| `entity` | `get_entity`, `get_entities` (several GUIDs), `get_entity_by_name`, `list_catalog_tables` (the tables of a schema), `describe_catalog_table` (Trino name `catalog.schema.table`), `describe_catalog_tables` (several), `get_entity_classifications`, `get_entity_audit` |
| `lineage` | `get_lineage` (depth and nodes bounded) |
| `glossary` | `list_glossaries`, `get_glossary`, `get_term` |
| `types` | `list_types`, `get_type` |
| `relationship` | `get_relationship` (not exposed by default: no tool answers the GUID it needs) |
| `admin` | `get_server_info` (version) |

Common rules:

- Each tool carries `readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true` and
  `openWorldHint=false`.
- Simple parameters, without `anyOf`.
- Text coming from Atlas (descriptions, names) is not trusted. Control, bidi and zero-width
  characters are removed, then the text is cut (`MCP_TEXT_CHARS`).
- The JSON answer is capped (`MCP_MAX_RESULT_BYTES`). Beyond it, lists are cut, and `truncated`
  and `truncated_reason` say so.
- Full names are shared with akko-mcp-trino. `describe_catalog_table` accepts `catalog.schema.table` and
  every table also answers `trino_names` (the list of its Trino names) when `ATLAS_CLUSTERS` allows the mapping.
- Errors: `{"error", "kind"}`, with the kinds `not_found`, `permission`, `invalid_argument`,
  `unavailable`, `time_budget`, `busy`, `rate_limited` and `too_large`.

### 3.3 Supervision

- **Audit.** A `tool_call` line with `atlas_user` (the user Atlas sees), `identity_mode`,
  `query_sha256` (for the DSL and the search, never the text), `entities` (GUIDs read, bounded),
  `rows`, `truncated` and the W3C trace. `refused`, `server_start` and `server_stop` lines.
- **Metrics.** `mcp_atlas_requests_total{outcome}`, `mcp_atlas_request_duration_seconds`,
  `mcp_atlas_tool_calls_total`, the refusals, the JWKS and `build_info`.
- **`/ready`.** Asks `admin/status` of each address: `ACTIVE` is ready, `PASSIVE` (the standby of
  an HA pair) moves on to the next address. The server's account is sent only when it is Basic or
  a Knox token, never with Kerberos nor in `jwt` mode, where a 401 or 403 proves Atlas answers.
  With an account, an active address is asked `admin/version` too, which needs credentials where
  the status may not: a wrong password is seen. With a cache.
- **A refused account is held.** After a 401 to the server's account, nothing is sent with it
  for 60 s, then twice as long after each refusal up to 15 min, or until its secret file changes:
  no wrong password locks the account in the directory behind Atlas.

### 3.4 Quality (aligned with akko-mcp-trino)

- Python ≥ 3.12, tested on 3.12 and 3.13.
- 100 % line and branch coverage.
- ruff (E, F, I, W, D for the package), mypy, pip-audit, licences without GPL or AGPL.
- pip-compile locks with hashes.
- Docker and UBI 9 images: read-only root, a non-root user (uid 10001 in the Debian image, 1001 in UBI 9,
  compatible with OpenShift's arbitrary uid).
- Helm chart, GitHub Actions CI, signed release (cosign, SBOM, provenance), Keycloak + Atlas
  integration run nightly (`watch.yml`).
- Documentation in EN and FR at parity, checked by a test.

## 4. Second phase: writing

It is not in 0.1.0. The foundation already prepares it:

- separate groups of tools (`MCP_TOOLSETS`);
- `MCP_READ_ONLY=true` by default;
- the caller's real identity, so that Atlas and Ranger decide.

Planned for 0.2:

- write tools in a `write` group, disabled by default;
- the `destructiveHint` annotation;
- a confirmation by MCP elicitation;
- an audit that keeps the fingerprint of the body sent.
