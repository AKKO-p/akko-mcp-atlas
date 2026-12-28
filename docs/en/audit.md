# Audit

**English** · [Français](../fr/audit.md)

## What the trail holds

The server writes one JSON line on the `mcp.audit` logger, to stderr, for each of these events:

| `event` | When |
|---|---|
| `tool_call` | every tool call, a plugin's included, whatever its outcome |
| `refused` | every request refused before a tool ran: at the door (no token, a token refused, a host, a body or a session the transport refuses), by the server's limits (`busy`, `rate_limited`), and a tool call the MCP SDK answered itself (`unknown_tool`, `invalid_arguments`) |
| `server_start` | once, as the process is about to serve, `seq` 0 |
| `server_stop` | once, as it stops, whichever way it stops |

The line is version 2 of the audit format shared by the AKKO MCP servers (`audit_version`). It
says who called which tool, from where, as which Atlas user, which entities were served and with
which outcome. It never holds the bearer token, a claim of a token that was not verified, the text
of a search or of a DSL query, the arguments of a tool or a value read: a leaked audit log must not
become a leaked credential or a leaked question. [`docs/audit-schema-v2.json`](../audit-schema-v2.json)
is the JSON schema of a line.

## A tool call

Here is one, in `json` format, in `jwt` mode, put on several lines for reading (the server writes
it on one):

```json
{
  "ts": "2026-12-16T09:41:07.512Z",
  "level": "INFO",
  "logger": "mcp.audit",
  "event": "tool_call",
  "request_id": "7f3a2c19e0b84d6a9c1e5b2f8d4a6c03",
  "tool": "describe_catalog_table",
  "subject": "alice",
  "client_id": "reporting-agent",
  "mcp_client": "claude-code/2.1.0",
  "client_ip": "198.51.100.7",
  "identity_mode": "jwt",
  "atlas_user": "alice",
  "ok": true,
  "error": "",
  "duration_ms": 184,
  "protocol_version": "2025-11-25",
  "rpc_id": "4",
  "mcp_session": "",
  "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736",
  "parent_span_id": "00f067aa0ba902b7",
  "trace_origin": "client",
  "token_id": "jti-0001",
  "query_sha256": "",
  "entities": ["3f6c1a52-8e0b-4b8e-9d2a-5c7e2f1b9a10"],
  "rows": 1,
  "truncated": false,
  "audit_version": 2,
  "instance": "3c9e1f7a2b64",
  "seq": 6,
  "transport": "streamable-http"
}
```

| Field | Meaning |
|---|---|
| `ts`, `event` | when the line was written (the end of the call, UTC, ISO 8601 with milliseconds), and `tool_call` |
| `request_id` | the `X-Request-Id` sent by the proxy or gateway in front of the server, when that peer is listed in `MCP_TRUSTED_PROXIES` and the id is a plain identifier (letters, digits, `.`, `_`, `:`, `-`, at most 128 characters), or one the server generated (a client that is no trusted proxy never chooses it); every response of the MCP endpoint echoes it, and every request the call sends to Atlas carries it as `X-Request-Id`. A call over stdio gets its own |
| `tool` | the tool called |
| `subject` | the verified caller, from `MCP_JWT_USER_CLAIM`; empty when no token was verified |
| `client_id` | the application the token was issued to, the first of `MCP_JWT_CLIENT_CLAIMS` the token carries; verified with the token, empty without one |
| `mcp_client` | `name/version` of the MCP client as it declared itself (`clientInfo`), cut to 64 and 32 characters, printable ASCII only. Declared, never verified. Empty for a client of the 2025-11-25 revision served without a session (`MCP_STATELESS_HTTP=true`, the default), which declares itself only in its initialization |
| `client_ip` | the address of the client: the peer's, or behind `MCP_TRUSTED_PROXIES`, the one their `X-Forwarded-For` gives ([Operations](operations.md#the-clients-address)); empty over stdio |
| `identity_mode` | `ATLAS_IDENTITY_MODE` |
| `atlas_user` | the user the server asked Atlas to serve the call's requests as: in `impersonation`, the caller, sent as `doAs`; in `jwt`, the caller's `subject`, whose token was exchanged (Atlas or Knox take the user from the exchanged token, which the server does not read: the same user when the identity provider keeps the claim Knox reads equal to `MCP_JWT_USER_CLAIM`); in `service`, `ATLAS_USER`, the Kerberos principal, or `knox-token` for a Knox token. Empty when the call sent no request (an argument refused first) |
| `ok`, `error` | the outcome; `error` is a code, never a message: Atlas's error code when it gave one (`ATLAS-404-00-005`), the class of any other error (`AtlasUnavailable`, `PermissionError`, `ValueError`, `CallTimeout` past the call's budget), `cancelled` when the client stopped waiting, the code a plugin names with `note(error=...)`, else `tool_error` |
| `duration_ms` | how long the call took |
| `protocol_version` | the MCP revision of the request, as the client declared it, 16 characters at most |
| `rpc_id` | the JSON-RPC id of the `tools/call` request, as the client sent it, 64 characters at most. Declared, never verified |
| `mcp_session` | the first 16 hexadecimal digits of the SHA-256 of the MCP session id, never the id; empty over stdio and without a session |
| `trace_id`, `parent_span_id`, `trace_origin` | the W3C trace the call belongs to, when the request carried a valid context: from the `traceparent` of the request's `_meta` (`client`), or from the `traceparent` header a trusted proxy set (`edge`); empty otherwise. The server makes none up. `tracestate` and `baggage` are never read |
| `token_id` | the token's `jti`, never the token |
| `query_sha256` | the SHA-256 of the query sent for the caller, in hexadecimal: for `search_dsl`, the DSL text; for `search_entities`, the parameters of the search as `key=value` lines joined by a newline, in the order `limit`, `offset`, `excludeDeletedEntities`, then `query`, `typeName`, `classification` when given (such as `limit=10\noffset=0\nexcludeDeletedEntities=True\nquery=payments`), or the DSL query the server writes when `term`, `database`, `owner`, `label`, `modified_after` or `missing` is given; for `describe_catalog_table`, the Trino name `catalog.schema.table` in lower case; for `get_entity_by_name`, the type name and the qualified name joined by a newline. Empty for the other tools. Hash the same text to find the calls that asked it |
| `entities` | the GUIDs of what the call asked for and served: the GUID an agent gave, noted before Atlas is asked (so that a refused or failed read still names its target), then the entities of a search or a lineage, the entity read, the glossaries listed, the glossary, term or relationship read. Up to `MCP_AUDIT_MAX_NAMES`; past them, `entities_cut` says how many more there were |
| `rows` | the items returned (entities, events, classifications, types...); `null` when the call returned none |
| `truncated`, `truncated_reason` | whether the answer was cut, and why: `limit` (a page or a bound of the tool) or `bytes` (`MCP_MAX_RESULT_BYTES`); the reason appears only when it was |
| `atlas_requests` | the requests sent to Atlas for the call, every address tried and every redirect included; only when the call sent one |
| `audit_version` | `2` |
| `instance`, `seq` | 12 hexadecimal digits drawn when the process starts, and the rank of the line in that process, from 1, every audit line counted, refusals included. A gap in `seq` within one `instance` is a line lost between the server and the store |
| `transport` | `stdio`, `streamable-http` or `sse` |
| `server` | `akko-mcp-atlas`, on every line of the trail: a store that keeps the trails of several MCP servers tells them apart by it |
| `line_cut` | only on a line cut to its bound, see below |

Each list keeps `MCP_AUDIT_MAX_NAMES` names (200 by default) and counts the others. A serialized
line never exceeds 15000 bytes, under the 16 KiB at which container runtimes split a line: past
it, the GUIDs of `entities` are dropped from the end and counted in `entities_cut`, and
`line_cut` is `true`; a value is never cut in two. A field an extension adds never takes the
place of a field of the core: it is dropped and counted in `extra_dropped`.

## A refused request

Every request refused before a tool runs writes one line, with `"event":"refused"`, and counts in
`mcp_atlas_request_refusals_total{reason}`. An example, a request without a token:

```json
{"ts":"2026-12-16T09:41:08.547Z","level":"INFO","logger":"mcp.audit","event":"refused","request_id":"b81e4d07a2c94f5e8d3a1c6b9e0f2a47","reason":"missing_token","status":401,"client_ip":"198.51.100.7","subject":"","client_id":"","audit_version":2,"instance":"3c9e1f7a2b64","seq":7,"transport":"streamable-http","server":"akko-mcp-atlas"}
```

| Field | Meaning |
|---|---|
| `reason` | why, a stable code from the table below |
| `status` | the HTTP status of the answer; `0` over stdio, and for a tool call refused by the server's limits, which is answered within MCP |
| `tool` | only for a tool call refused before it ran: the tool asked for, as the client wrote it (printable ASCII, at most 128 characters) |
| `mcp_client`, `identity_mode`, `protocol_version`, `rpc_id`, `mcp_session`, `trace_id`, `parent_span_id`, `trace_origin`, `token_id` | only for a tool call refused before it ran, as on a `tool_call` line: a refusal joins the client's trace and JSON-RPC id like a call that ran. Over streamable HTTP without a session (`MCP_STATELESS_HTTP=true`, the default), `mcp_session` is empty on these lines too, and so is `mcp_client` for a client of the 2025-11-25 revision, which declares itself only in its initialization: such a refusal joins its client by `request_id`, `rpc_id`, `trace_id` and `token_id`, never by session |
| `subject`, `client_id` | those of a token that was verified (a refusal after the token); empty otherwise. A token the server could not verify names nobody |
| `repeated`, `since`, `client_ips`, `client_ips_cut` | only on the line that counts refusals not written one by one (below) |

| Reason | Status | When |
|---|---|---|
| `missing_token` | 401 | no bearer, with `MCP_AUTH_REQUIRED=true` |
| `invalid_token` | 401 | a bearer that does not parse as a JWT, or any other failure of the check |
| `bad_signature` | 401 | the signature does not match the key |
| `unknown_key` | 401 | no key of the JWKS matches the token's `kid` |
| `jwks_unreachable` | 401 | the last read of the JWKS failed, and the server holds no key for the token's `kid` |
| `wrong_algorithm` | 401 | an algorithm outside `MCP_JWT_ALGORITHMS` |
| `wrong_audience` | 401 | no audience this server accepts, or the audience requested for Atlas |
| `wrong_issuer` | 401 | another issuer than `MCP_OIDC_ISSUER` |
| `token_expired`, `token_not_yet_valid` | 401 | past `exp`, or before `nbf` or `iat`, beyond `MCP_JWT_LEEWAY_SECONDS` |
| `missing_claim` | 401 | no `exp`, `iss` or `aud` |
| `no_user_claim` | 401 | no usable `MCP_JWT_USER_CLAIM` |
| an extension's reason | its own | a short lower-case word; any other is written and counted as `extension_refused` |
| `host_not_allowed` | 421 | a `Host` outside `MCP_ALLOWED_HOSTS` |
| `origin_not_allowed` | 403 | an `Origin` header while `MCP_ALLOWED_HOSTS` is set |
| `payload_too_large` | 413 | a body larger than any call this server accepts |
| `request_body_timeout` | 408 | a body not received whole within `MCP_REQUEST_BODY_SECONDS` |
| `session_invalid` | 404 | an MCP session the server does not know, or one another caller opened |
| `not_found` | 404 | a path the server does not serve |
| `bad_request`, `method_not_allowed`, `not_acceptable`, `unsupported_media_type`, `conflict` | 400, 405, 406, 415, 409 | what the MCP transport refuses |
| `transport_refused` | any other | any other status the transport refuses with |
| `busy` | 0 | a tool call past `MCP_MAX_CONCURRENT_CALLS` |
| `caller_busy` | 0 | a tool call past `MCP_MAX_CONCURRENT_CALLS_PER_CALLER` |
| `rate_limited` | 0 | a tool call past the caller's or the application's rate |
| `audit_unavailable` | 0 | a tool call while the audit cannot be written, with `MCP_AUDIT_REQUIRED=true` |
| `unknown_tool` | 0 | a tool call for a name this server does not serve (a tool left out by `MCP_TOOLS` or `MCP_EXCLUDE_TOOLS` included) |
| `invalid_arguments` | 0 | a tool call whose arguments the tool's input schema refuses (a missing or mistyped argument); the MCP SDK answers it, no tool runs |
| `cancelled` | 0 | a tool call the client cancelled before its tool ran |

A connection closed after `MCP_REQUEST_HEADER_SECONDS` without a complete request is counted
(`request_header_timeout`) but writes no line: no request was made.

One reason and one verified caller write at most `MCP_AUDIT_REFUSALS_PER_MINUTE` (600) lines a
minute; the requests without a verified caller count together. The others of that minute are
counted in one `refused` line, written at its end or at the stop: `repeated` says how many,
`since` from when, `client_ips` the first 20 addresses and `client_ips_cut` how many more. It
stands for many requests, so it names no `tool`, `rpc_id`, session or trace. A
refusal counted takes no `seq`. The metric counts every one of them.

A tool that fails (Atlas refused the caller, the tool refused an argument's value, Atlas is
unavailable) is a `tool_call` with `"ok": false`, not a refusal; arguments the input schema
refuses never reach the tool, and are `invalid_arguments`. Requests to the health port are not audited.

## The server's start and stop

Every process opens its audit with a `server_start` line, `seq` 0, and closes it with a
`server_stop` line:

```json
{"ts":"2026-12-16T09:30:02.114Z","level":"INFO","logger":"mcp.audit","event":"server_start","version":"0.1.0","build":"","python":"3.12.16","mcp_sdk":"2.3.0","atlas_client":"0.28.1","identity_mode":"jwt","auth_required":true,"audit_required":false,"trusted_proxies":0,"extensions":[],"tools":["search_entities","search_dsl","get_catalog_overview","get_entity","get_entities","get_entity_by_name","list_catalog_tables","describe_catalog_table","describe_catalog_tables","get_entity_classifications","get_entity_audit","get_lineage","list_glossaries","get_glossary","get_term","list_types","get_type","get_server_info"],"limits":{"max_result_bytes":262144,"search_max_limit":100,"lineage_max_depth":6,"call_timeout_s":60.0,"max_concurrent_calls":32,"rate_limit_caller":600,"rate_limit_client":0},"atlas":{"addresses":2,"https":true,"auth":"none","tls_verify":"ca","trino_catalogs":["hive","iceberg"],"table_types":["hive_table","iceberg_table"],"max_response_bytes":4194304},"otel":"off","config_sha256":"4d1f0b9a7c2e3856d0a4f1b7e9c25a3d6b8f0e1c4a7d9b2e5f3c6a0d8b1e4f72","audit_version":2,"instance":"3c9e1f7a2b64","seq":0,"transport":"streamable-http","server":"akko-mcp-atlas"}
{"ts":"2026-12-16T10:20:41.903Z","level":"INFO","logger":"mcp.audit","event":"server_stop","reason":"signal","uptime_s":3039.789,"calls":42,"last_seq":57,"audit_version":2,"instance":"3c9e1f7a2b64","seq":58,"transport":"streamable-http","server":"akko-mcp-atlas"}
```

| Field | Meaning |
|---|---|
| `version`, `build` | the package's version, and the commit the image was built from; `build` is empty outside an image built with `BUILD_COMMIT` |
| `python`, `mcp_sdk`, `atlas_client` | the versions of Python, of the MCP SDK and of httpx, the HTTP client that reads Atlas |
| `identity_mode`, `auth_required`, `audit_required`, `trusted_proxies` | the identity mode, whether a token is required, whether the audit is (`MCP_AUDIT_REQUIRED`), how many networks `MCP_TRUSTED_PROXIES` lists |
| `extensions`, `tools` | the extensions loaded, the tools exposed (a plugin's included) |
| `limits` | `max_result_bytes`, `search_max_limit`, `lineage_max_depth`, `call_timeout_s`, `max_concurrent_calls`, the two rates per minute |
| `atlas` | how Atlas is read, without an address or a secret: `addresses` (how many), `https` (whether every one is), `auth` (`none` in `jwt`, `kerberos`, `basic` or `knox`), `tls_verify` (`system` or `ca`), `trino_catalogs`, `table_types`, `max_response_bytes` |
| `otel` | `off` or `on` (`MCP_OTEL`) |
| `config_sha256` | the SHA-256 of a canonical form of every setting of the server (`MCP_*`, and the token exchange's), sorted by name, in which every secret (`MCP_USER_TOKEN`, the token exchange's client secret) is only `set` or `unset`: changing a secret leaves it, changing a limit changes it. It covers the Atlas connection too: its addresses (`ATLAS_URL`), `ATLAS_CLUSTERS`, the SHA-256 of the file of `ATLAS_CA_BUNDLE` and its other settings, the password or token and `ATLAS_PROXY` only `set` or `unset`. A server pointed at another Atlas, or trusting another CA, has another digest |
| `reason` | why the server stopped: `signal` (SIGTERM, Ctrl+C), `stdin_closed` (the host closed stdio), `error` (a start that failed, such as a port in use, or an exception) |
| `uptime_s`, `calls`, `last_seq` | seconds since the start, tool calls answered, `seq` of the line before the stop |

A process killed outright (SIGKILL, out of memory) writes no `server_stop`: a `server_start`
without one is a process that did not end by itself.

## Joining a call to Atlas and Ranger

The audit line names the user Atlas was asked to serve (`atlas_user`), the time, how many
requests the call sent (`atlas_requests`) and the GUIDs served. Each of those requests carries the
line's `request_id` as `X-Request-Id`. Atlas and Ranger do not record that header; a proxy in
front of Atlas that logs it (an ingress, a service mesh, an
API gateway) joins its access log to the line by it. Atlas and Ranger keep their own trails:

- **Ranger's audit of the Atlas service** records each access decision with the user, the
  resource (the entity type, classification or GUID) and the time. In `jwt` and `impersonation`,
  its user is the caller, `atlas_user`; join on the user and a time window around `ts` minus
  `duration_ms`.
- **Atlas's entity audit** (`get_entity_audit`) records changes, not reads: this server makes
  none.
- **Knox's audit**, in `jwt` mode, records each request through its topology with the user the
  token named.

Atlas, Ranger and Knox see the server's address (the pod's, or the egress's), never the
caller's: only this server's line holds `client_ip`. Without a shared request id in their own
records, the join is the user and a time window: two calls of one user within the same second
are told apart by `request_id` only where a proxy logged it.

In `service` mode, Atlas and Ranger see one account for every caller: only this server's line
says who asked (`subject`, `client_id`, `client_ip`). Keep it as the trail of record.

## Alongside akko-mcp-trino

An agent that reads the catalogue through this server and the data through akko-mcp-trino
leaves two trails. Kept in one store, they read as one, by these fields:

| akko-mcp-atlas | akko-mcp-trino | Notes |
|---|---|---|
| `server` (`akko-mcp-atlas`) | none | tells the two trails apart in one store; akko-mcp-trino's lines have no such field, so select them as the lines without it, or by the logger's source |
| `ts`, `event`, `request_id`, `tool` | the same | `tool` names differ: no tool has the same name on both servers (`describe_catalog_table` here, `describe_table` there) |
| `subject`, `client_id`, `mcp_client`, `client_ip` | the same | the same caller, when both servers verify tokens of the same identity provider with the same `MCP_JWT_USER_CLAIM` |
| `identity_mode` | the same | the values differ in meaning: Atlas's modes and Trino's |
| `atlas_user` | `trino_user` | who the system behind saw: in `service` mode, the account |
| `ok`, `error`, `duration_ms` | the same | `error` holds Atlas's code here, Trino's error name there |
| `protocol_version`, `rpc_id`, `mcp_session`, `token_id` | the same | per server: a host opens one session with each |
| `trace_id`, `parent_span_id`, `trace_origin` | the same | the only field that joins one agent's step across both servers |
| `query_sha256` | `sql_sha256` | a digest of what was asked, never comparable between the two |
| `entities`, `entities_cut` | `tables`, `tables_cut` | GUIDs here, Trino names there; `trino_names` in a table's answer maps one to the other |
| `rows`, `truncated`, `truncated_reason` | the same | |
| `atlas_requests` | `query_ids` | the requests sent to Atlas, the queries Trino ran |
| `audit_version`, `instance`, `seq`, `transport` | the same | `seq` numbers each process's lines, per server |

**The trace is what joins them.** Nothing else ties a call to the catalogue to the query that
follows it: two servers, two sessions, two request ids. A host that sends a W3C `traceparent` in
each request's `_meta`, or a gateway that sets the header in front of both servers (listed in
`MCP_TRUSTED_PROXIES`), gives both lines the same `trace_id`. Without one, only the caller and a
time window remain, which do not tell two steps of one agent from two agents of one person.

## Sending the trail to a SIEM

The server writes to stderr and keeps nothing: shipping, keeping and protecting the lines is the
job of the platform. In a pod, the cluster's collector reads them; select the lines of the
`mcp.audit` logger (with `MCP_LOG_FORMAT=json`, `"logger":"mcp.audit"`) and send them to the SIEM.
Alert on a gap in `seq` within one `instance`, on `mcp_atlas_audit_lines_dropped_total` and on
`mcp_atlas_audit_stalled` ([Operations](operations.md#when-the-log-output-breaks)). Where a call
must never be served without its line, set `MCP_AUDIT_REQUIRED=true`.

## Retention and integrity

A pod's own log is rotated by the kubelet and goes with the pod: without a collector there is no
durable audit. Keep the lines in a store that the server's operators cannot alter, for the time
your regulation asks. `instance` and `seq` let the store prove that no line is missing between a
`server_start` and its `server_stop`; `config_sha256` says which configuration served a call.
