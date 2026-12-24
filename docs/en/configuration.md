# Configuration

**English** · [Français](../fr/configuration.md)

The server reads every setting from the environment; nothing is hardcoded. An extension reads its
own variables from the same environment. `akko-mcp-atlas --check` prints the effective
configuration, never a secret. A "startup error" below means the server refuses to start and
says why.

A boolean setting takes `true` or `false` only, whatever the case and surrounding spaces. Any
other value (`1`, `yes`, a typo) is a startup error, and `--check` names the variable, the value
received and the values allowed: a setting that protects the server is never read as off by
accident. A number of seconds is a finite number: `nan` and `inf` are startup errors.

The settings come in two families. The `ATLAS_*` variables describe the connection to Atlas and
the identity it is read as; they are checked once at start, and their messages never name an
address, a proxy or a secret. The `MCP_*` variables describe the server itself: the door, the
tools and their bounds, the audit and the process.

## Atlas

| Variable | Meaning | Default |
|---|---|---|
| `ATLAS_URL` | the address of Atlas, or several addresses separated by commas for a high-availability pair: through Knox, `https://<knox>:8443/gateway/<topology>/atlas`; directly, `https://<host>:21443` (TLS) or `http://<host>:21000`. The server adds `/api/atlas/...` itself. Each address is an `http` or `https` URL with a host, without credentials, query or fragment; a trailing `/` is dropped. See [Compatibility](compatibility.md#addresses) | none (required) |
| `ATLAS_IDENTITY_MODE` | who Atlas sees: `jwt`, `impersonation` or `service` (see [Identity](identity.md)). An unknown or empty value is a startup error | `jwt` |
| `ATLAS_AUTH` | how the server authenticates its own requests: `kerberos` in `impersonation` (required); `basic`, `knox` or `kerberos` in `service`. Must be unset in `jwt`, which holds no account | `basic` in `service` |
| `ATLAS_USER` | `service` with `basic`: the Atlas account | none |
| `ATLAS_PASSWORD`, `ATLAS_PASSWORD_FILE` | `service` with `basic`: its password, or the path of a file that holds it. A file is read again when it is rotated (a new file, a new time or size); a rotation to an empty file keeps the last good value and logs a warning. Refused when an address of `ATLAS_URL` is plain `http` to another host | none |
| `ATLAS_KNOX_TOKEN`, `ATLAS_KNOX_TOKEN_FILE` | `service` with `knox`: a Knox token, sent as `Authorization: Bearer`, or the path of a file that holds it, read again when rotated. Refused with `ATLAS_USER` or `ATLAS_PASSWORD`, and over plain `http` to another host | none |
| `ATLAS_PRINCIPAL`, `ATLAS_KEYTAB` | `kerberos`: the server's principal and the path of its keytab, which must be readable. Needs the `kerberos` extra (`pyspnego`); refused with any `basic` or `knox` setting | none (required with `kerberos`) |
| `ATLAS_SPN` | `kerberos`: the service principal of Atlas, as `<service>@<host>` (such as `HTTP@atlas.example.com`) | `HTTP@<host of the request>` |
| `ATLAS_CA_BUNDLE` | the path of a CA bundle (PEM) to verify Atlas's certificate against. There is no setting that turns certificate verification off | the system's trust store |
| `ATLAS_PROXY` | an `http` or `https` proxy for the requests to Atlas. The environment's `HTTP_PROXY`, `HTTPS_PROXY` and `.netrc` are never read. Through a proxy, plain `http` crosses the network even to a loopback address: a password or a Knox token over it is refused | none |
| `ATLAS_TIMEOUT_SECONDS` | the most seconds one request to one address may take, above 0. A request also waits no longer than what is left of its call's budget. A request sent and not answered in time is not sent again to another address (it may still be running): the call answers `unavailable`, or `time_budget` when the call's budget cut the wait | `10` |
| `ATLAS_CONNECT_TIMEOUT_SECONDS` | the most seconds a connection to one address may take to open, above 0 and below `ATLAS_TIMEOUT_SECONDS`, so that a silent address gives way to the next one in time | `2` |
| `ATLAS_MAX_CONCURRENT_REQUESTS` | requests to Atlas in flight in the process, all calls together, from 1 to 256; also the threads of the Kerberos negotiations | `16` |
| `ATLAS_MAX_RESPONSE_BYTES` | the longest body of one answer of Atlas, once decompressed, from 1048576 to 67108864. Read as a stream and stopped past the bound: the call answers `too_large`. Each request in flight may hold this much, about 6 times over once parsed | `4194304` |
| `ATLAS_CLUSTERS` | JSON object mapping each Trino catalog to its Atlas cluster, such as `{"hive": "primary", "iceberg": "primary"}`. Catalogs are folded to lower case; a catalog named twice once folded is a startup error. Used by `describe_catalog_table` and for `trino_names` (see [The tools](tools.md#describe_catalog_table)) | none: no Trino name is resolved |
| `ATLAS_TABLE_TYPES` | the entity types of a table, comma-separated, in the order `describe_catalog_table` tries them | `hive_table,iceberg_table` |
| `ATLAS_CATALOG_TABLE_TYPES` | JSON object giving Trino catalogs the types of `ATLAS_TABLE_TYPES` their tables have, such as `{"hive": ["hive_table"], "iceberg": ["iceberg_table"]}`. Set it when several catalogs read one cluster: `trino_names` then names each table under the catalogs that can read it. A catalog outside `ATLAS_CLUSTERS`, or a type outside `ATLAS_TABLE_TYPES`, is a startup error | every type for every catalog |

The rules of each identity mode, checked at start:

| Mode | Takes | Refuses |
|---|---|---|
| `jwt` | the `ATLAS_TOKEN_EXCHANGE_*` settings below | `ATLAS_AUTH`, every account setting (`ATLAS_USER`, `ATLAS_PASSWORD*`, `ATLAS_KNOX_TOKEN*`, `ATLAS_PRINCIPAL`, `ATLAS_KEYTAB`, `ATLAS_SPN`), and any `http` address to another host |
| `impersonation` | `ATLAS_AUTH=kerberos`, `ATLAS_PRINCIPAL`, `ATLAS_KEYTAB`, `ATLAS_IMPERSONATION_CHECK_USER` (a user the proxy-user rule allows, other than the principal: the server starts only when Atlas serves `admin/session` with `doAs=<it>` as that user), optionally `ATLAS_SPN` | another `ATLAS_AUTH`, a user, a password or a token, and any `http` address to another host |
| `service` | one account: `ATLAS_USER` and `ATLAS_PASSWORD` (or its file), `ATLAS_KNOX_TOKEN` (or its file), or `ATLAS_AUTH=kerberos` with its principal and keytab | no account, an account half given (a user without a password), a password or a Knox token over `http` to another host. Kerberos over `http` starts, with a warning |

`http` to a loopback address (`localhost`, `127.0.0.0/8`, `::1`) never leaves the host and is
taken as `https` is: a sidecar, a forwarded port, a local Atlas.

## Token exchange

The `jwt` mode only. The server is an OAuth client of the identity provider: it presents the
caller's verified token and asks for a token whose audience is Atlas (Knox).

| Variable | Meaning | Default |
|---|---|---|
| `ATLAS_TOKEN_EXCHANGE_URL` | the identity provider's token endpoint; `https` only, since it carries a client secret | none (required in `jwt`) |
| `ATLAS_TOKEN_EXCHANGE_CLIENT_ID` | this server's confidential client at the identity provider, sent with Basic authentication | none (required in `jwt`) |
| `ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET`, `ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET_FILE` | its secret, or the path of a file that holds it, read again when the file is rotated (a mounted secret), the last value kept while it cannot be read. `--check` says it is set, never what it is | none (required in `jwt`) |
| `ATLAS_TOKEN_EXCHANGE_AUDIENCE` | the audience of the token requested for Atlas, the one Knox accepts. Never an audience this server accepts: an overlap is a startup error | none (required in `jwt`) |
| `ATLAS_TOKEN_EXCHANGE_SCOPE` | scopes to request with this token, space-separated | none |
| `ATLAS_TOKEN_EXCHANGE_VERIFY` | TLS verification of the token endpoint: `true`, `false`, or the path of a CA bundle. A value such as `1`, `0`, `yes` or `no` is a startup error; `false` is warned of | `true` |
| `ATLAS_TOKEN_EXCHANGE_TIMEOUT_SECONDS` | the most seconds one exchange may take in all, above 0. Calls that arrive together with the same token share one exchange | `10` |

An exchanged token is kept in memory, keyed by a hash of the caller's token, until 30 seconds
before it expires, for 1024 callers at most.

## Identity

| Variable | Meaning | Default |
|---|---|---|
| `MCP_AUTH_ENABLED` | verify the callers' bearer tokens | `true` |
| `MCP_AUTH_REQUIRED` | refuse with `401` a request without a valid token. `true` with `MCP_AUTH_ENABLED=false` is a startup error | `true` |
| `MCP_JWKS_URL` | the identity provider's JWKS endpoint; plain `http` is warned of | none (required when authentication is enabled) |
| `MCP_OIDC_ISSUER` | the issuer a token must carry (`iss`) | none (required when authentication is enabled) |
| `MCP_OIDC_AUDIENCE` | the audience a token must carry: the one the identity provider gives tokens issued for this server (RFC 8707); never Atlas's | none (this or `MCP_RESOURCE_URL` is required when authentication is enabled) |
| `MCP_RESOURCE_URL` | this server's canonical URL, such as `https://mcp.example.com/mcp`. It is accepted as an audience, and named in the protected resource metadata the server then publishes (RFC 9728) and in the challenge of a `401` | none |
| `MCP_JWT_LEEWAY_SECONDS` | tolerance on `exp`, `nbf` and `iat` for clock drift between the issuer and this server, 0 to 300 | `30` |
| `MCP_JWKS_TIMEOUT_SECONDS` | the most seconds one read of the JWKS may take in all, above 0 | `5` |
| `MCP_JWKS_CACHE_SECONDS` | how long the keys read from the JWKS are kept, at least `MCP_JWKS_MIN_REFRESH_SECONDS` | `300` |
| `MCP_JWKS_MIN_REFRESH_SECONDS` | the shortest interval between two reads of the JWKS, a failed read included, 1 or more | `30` |
| `MCP_JWT_ALGORITHMS` | the signature algorithms a token may use, comma-separated, among `RS256`, `RS384`, `RS512`, `PS256`, `PS384`, `PS512`, `ES256`, `ES384` and `ES512`. A shared-secret algorithm (such as `HS256`) or `none` is a startup error | `RS256` |
| `MCP_JWT_USER_CLAIM` | the claim that names the user, as Atlas and Ranger know them. Keycloak puts an opaque id in `sub`: name `preferred_username` (or the claim your directory fills). A token without the claim is refused; no other claim is tried. In `impersonation`, the value must also match `[A-Za-z0-9._@-]` (1 to 256 characters) | `sub` |
| `MCP_JWT_CLIENT_CLAIMS` | the claims that name the application a token was issued to, comma-separated, in order: the first the token carries wins | `azp,client_id` |
| `MCP_JWT_SCOPE_CLAIMS` | the claims that hold a token's scopes, comma-separated, in order; a space-delimited string or a list of strings | `scope` |
| `MCP_ALLOWED_HOSTS` | Host header filter (the SDK's DNS rebinding protection): `host` or `host:port` entries, comma-separated, `host:*` for any port. Once the filter is on, a request that carries an `Origin` header is refused (403). Empty serves any Host | none (off) |

[Identity](identity.md#token-verification) says which combinations stop the server from starting.

## Tools exposed

| Variable | Meaning | Default |
|---|---|---|
| `MCP_TOOLSETS` | comma-separated groups of built-in tools: `search`, `entity`, `lineage`, `glossary`, `types`, `relationship`, `admin` (see [The tools](tools.md#overview)). Set to an empty value, no group | unset: every group but `relationship`, eighteen tools |
| `MCP_TOOLS` | comma-separated built-in tools added to the groups | none |
| `MCP_EXCLUDE_TOOLS` | comma-separated tools left out, a plugin's or an extension's included; it wins over the two others | none |
| `MCP_READ_ONLY` | kept for the write tools of a later release: this release has none, and `false` is a startup error | `true` |

A tool left out is not registered: it is absent from `tools/list`, and a call to it is refused as
one to an unknown tool. A name that is no group or no tool refuses to start, and so does a choice
that leaves no tool. The instructions sent to MCP hosts tell an
agent how to read the catalogue in few calls, with the tools exposed only; when one
of the tools of the default choice is not exposed, they list those that are.

## Bounds of the tools

| Variable | Meaning | Default |
|---|---|---|
| `MCP_SEARCH_LIMIT` | entities in one page of `search_entities` and `search_dsl`, glossaries in one page of `list_glossaries`, when the agent gives `limit` 0; from 1 to `MCP_SEARCH_MAX_LIMIT` | `25` |
| `MCP_SEARCH_MAX_LIMIT` | the largest `limit` an agent may ask for, from 1 to 1000 | `100` |
| `MCP_SEARCH_MAX_OFFSET` | the largest `offset`, from 0 to 1000000000: an agent in a loop does not page through the whole catalogue | `10000` |
| `MCP_QUERY_MAX_CHARS` | the longest text of a basic search (`query` of `search_entities`), from 16 to 100000 characters | `500` |
| `MCP_DSL_MAX_CHARS` | the longest DSL query of `search_dsl`, from 16 to 100000 characters | `2000` |
| `MCP_LINEAGE_DEPTH` | the depth of `get_lineage` when the agent gives `depth` 0, from 1 to `MCP_LINEAGE_MAX_DEPTH` | `3` |
| `MCP_LINEAGE_MAX_DEPTH` | the largest depth an agent may ask for, from 1 to 20 | `6` |
| `MCP_LINEAGE_MAX_ENTITIES` | the entities a lineage answer keeps, from 1 to 100000; the others are counted in `entities_cut` | `200` |
| `MCP_MAX_RELATIONS` | the objects one list of an answer keeps (the columns of a table, the terms of a glossary, the entities a term is assigned to...), from 1 to 100000; the others are counted in `<list>_cut` | `200` |
| `MCP_AUDIT_EVENTS` | the events of `get_entity_audit` when the agent gives `count` 0, from 1 to `MCP_AUDIT_EVENTS_MAX` | `25` |
| `MCP_AUDIT_EVENTS_MAX` | the largest `count` an agent may ask for, from 1 to 1000 | `100` |
| `MCP_TEXT_CHARS` | the characters one text of the catalogue keeps (a description, a definition), from 1 to 1000000, once cleaned; a field cut is named in `cut` | `2000` |
| `MCP_MAX_RESULT_BYTES` | the most JSON bytes of one answer, from 4096 to 67108864. Past it, lists lose items from their end, each counted in `<list>_cut`, then long texts are cut and the largest fields dropped, and `truncated` with `truncated_reason` `bytes` say so; an answer that cannot fit is a `too_large` error | `262144` |

## Calls at once, rate limits and time

Every tool call runs through the same gate: the rate limits first, then a slot among the calls
at once, then the call's budget. A call the gate refuses runs nothing: the agent receives an
MCP tool error (`isError: true`) whose text is `{"error", "kind", "hint", "retry_after_seconds"}`,
`kind` being `busy` or `rate_limited`, and the audit writes a `refused` line.
`retry_after_seconds` is the time until one more call passes for `rate_limited`, and a short
fixed pause, 2 s, for `busy` (a slot frees when a call in flight ends, which no one knows in
advance): an agent waits at least that long, adds jitter, and waits longer on a second refusal. The
limits are kept in the memory of each process: read [Security](security.md#rate-limits) for what
that means with several replicas.

| Variable | Meaning | Default |
|---|---|---|
| `MCP_CALL_TIMEOUT_SECONDS` | time budget of one tool call, every Atlas request and token exchange of the call included, counted from the call's arrival. Past it, no request starts, those in flight are cancelled and the agent gets a `time_budget` error. `0` sets no budget, and is warned of | `60` |
| `MCP_MAX_CONCURRENT_CALLS` | tool calls one process runs at once, from 1 to 1024. Past them, a call is refused `busy` at once, never queued | `32` |
| `MCP_MAX_CONCURRENT_CALLS_PER_CALLER` | how many of those calls one caller may run at once, up to 1024, `0` for no limit of its own. Past it, only that caller is refused `busy`, and the audit says `caller_busy`. The default keeps one agent that fans out its calls from taking every slot of the pod | `4` |
| `MCP_RATE_LIMIT_CALLER_PER_MINUTE` | calls a minute each caller may make, `0` for no limit. The caller is the verified subject; without one, in `service` mode, every call counts as the service account, and otherwise as one shared caller | `600` |
| `MCP_RATE_LIMIT_CALLER_BURST` | calls a caller may make at once before the rate applies, from 1 to 1000000 | `60` |
| `MCP_RATE_LIMIT_CLIENT_PER_MINUTE` | calls a minute each client application may make, whoever its user, `0` for no limit. The application is the verified `client_id` of the token (`MCP_JWT_CLIENT_CLAIMS`) | `0` |
| `MCP_RATE_LIMIT_CLIENT_BURST` | calls an application may make at once before the rate applies, from 1 to 1000000 | `600` |

## Serving

| Variable | Meaning | Default |
|---|---|---|
| `MCP_TRANSPORT` | `streamable-http`, `sse` or `stdio` | `streamable-http` |
| `MCP_PORT`, `MCP_HEALTH_PORT` | listening ports, HTTP transports only; the server listens on every interface | `3000`, `3001` |
| `MCP_SERVER_NAME` | name announced to hosts | `atlas-mcp` |
| `MCP_USER_TOKEN` | stdio only: the user's access token, verified like a bearer header; in `jwt` mode, it is also the token exchanged for Atlas | none (required over stdio when `MCP_AUTH_REQUIRED=true`) |
| `MCP_STATELESS_HTTP` | `streamable-http` only: `true` serves each request on its own, without a session, so any replica answers any client; `false` keeps a session per client in the process, and a client of a 2025 revision then needs an affinity to one replica | `true` |
| `MCP_READY_TIMEOUT_SECONDS` | the most seconds `/ready` waits for Atlas, above 0; past it, `/ready` answers `atlas_timeout` | `3` |
| `MCP_READY_CACHE_SECONDS` | how long a failed answer of `/ready` is kept, 0 or more. `0` probes on every request | `5` |
| `MCP_READY_KEEP_SECONDS` | how long a `ready` answer is kept, when longer than `MCP_READY_CACHE_SECONDS`. A request Atlas answered for a tool since counts as a probe | `60` |
| `MCP_SHUTDOWN_DELAY_SECONDS` | HTTP transports: on SIGTERM, seconds the server keeps serving, each answer closing its connection, so that the load balancer and the clients move to the other replicas | `5` |
| `MCP_SHUTDOWN_TIMEOUT_SECONDS` | HTTP transports: then, seconds the calls in flight have to end before the server cancels their Atlas requests and exits | `MCP_CALL_TIMEOUT_SECONDS`, else `120` |
| `MCP_REQUEST_HEADER_SECONDS` | HTTP transports, both ports: seconds a connection has to send a complete request (its headers), 0 or more. `0` sets no limit | `30` |
| `MCP_REQUEST_BODY_SECONDS` | HTTP transports: seconds a request has to send its whole body, 0 or more. Past it, the request is answered `408`. `0` sets no limit. The size of a body is bounded too (see [Security](security.md#requests-that-never-end)) | `30` |

## Audit and logs

| Variable | Meaning | Default |
|---|---|---|
| `MCP_AUDIT_MAX_NAMES` | the GUIDs the `entities` list of a call's audit line keeps, from 1 to 100000. The others are counted in `entities_cut`, never written | `200` |
| `MCP_AUDIT_REFUSALS_PER_MINUTE` | the `refused` lines of one reason and one verified caller written a minute. Past it, one line counts the others (`repeated`). `0` writes every one | `600` |
| `MCP_AUDIT_REQUIRED` | `true`: no tool call runs while the audit line cannot be written, and an answer leaves only once its line is written; the agent receives `audit_unavailable`, and `/ready` answers 503. `false`: the calls are served, and the lines wait for room | `false` |
| `MCP_LOG_FORMAT` | `text` (`LEVEL:logger:message`) or `json` (one JSON object a line, the audit's fields at the top level) | `text` |
| `MCP_LOG_LEVEL` | the level of the technical log: `DEBUG`, `INFO`, `WARNING` or `ERROR`. The audit is written at every level | `INFO` |
| `MCP_SDK_LOG_LEVEL` | the level of the MCP SDK's own loggers (`mcp.*`, the audit excepted). At `INFO` they write session ids, at `DEBUG` the requests, arguments included: raise it for a diagnosis only | `WARNING` |
| `MCP_OTEL` | `on` sends the server's own OpenTelemetry spans, one a request, to the exporter the standard `OTEL_*` variables set; it needs the `otel` extra, or the server refuses to start. `off` sends none, and removes the MCP SDK's spans (see [Operations](operations.md#opentelemetry)) | `off` |
| `MCP_TRUSTED_PROXIES` | the proxies in front of the server, comma-separated CIDR or addresses: the audit reads the client's address from their `X-Forwarded-For`, from the right, the `traceparent` header they set links a call's line to their trace, and the `X-Request-Id` they set is the line's `request_id` (from any other peer, the server generates its own). An entry that does not parse refuses to start | none: the address of the peer |

## Plugins and extensions

| Variable | Meaning | Default |
|---|---|---|
| `MCP_TOOL_PLUGINS` | comma-separated names of registrars installed under the entry point group `akko_mcp_atlas.tools` | none |
| `MCP_EXTENSIONS` | comma-separated names of extensions installed under the entry point group `akko_mcp_atlas.extensions` | none |

An unknown name refuses to start. [Developers](developers.md) says what each may add.

## Environment the server does not own

| Variable | Effect |
|---|---|
| `OTEL_*` | with `MCP_OTEL=on`, the standard OpenTelemetry variables set the exporter and the sampling |
| `OTEL_PYTHON_TRACER_PROVIDER` | when it names a provider no installed package provides, the server removes it at start, says so, and emits no span |
| `HTTP_PROXY`, `HTTPS_PROXY`, `NO_PROXY` | never read for Atlas, nor for `/ready` (`ATLAS_PROXY` is); the reads of the JWKS and the token exchange go through them, as the usual Python HTTP clients do, so that a corporate proxy reaches the identity provider |
