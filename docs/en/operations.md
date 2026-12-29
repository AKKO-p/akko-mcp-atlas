# Operations

**English** · [Français](../fr/operations.md)

## Refusals

Every refusal carries `X-Reason` and the request id, never the token. The core refuses with
`401 unauthenticated` a request without a valid token (none, forged, expired, or issued for
another audience, Atlas's included), and says in the body what to send:

```json
{"error": "unauthenticated", "message": "this server requires a bearer token issued for it by the identity provider: send Authorization: Bearer <access token>"}
```

When `MCP_RESOURCE_URL` is set, the server publishes its protected resource metadata at
`/.well-known/oauth-protected-resource`, and under the path of the URL, such as
`/.well-known/oauth-protected-resource/mcp`. The metadata names the resource and
`MCP_OIDC_ISSUER` as its authorization server, and the `401` carries
`WWW-Authenticate: Bearer resource_metadata="…"`, as the MCP authorization specification asks.
An extension's guards add their own reasons, and its documents and challenges take precedence
over the core's. Every reason the audit writes is in [Audit](audit.md#a-refused-request).

A tool call the server's limits refuse is answered within MCP, as a tool error (`isError: true`)
whose text is `{"error", "kind", "hint", "retry_after_seconds"}`: `busy` (2 s, a fixed pause)
or `rate_limited` (the time until one more call passes).

## Warnings

A configuration that leaves something open is reported in three places: a `WARNING` line at
start, `--check`, and the `instructions` of the MCP initialization, sent to every host. The server
warns in these cases, with this text:

| Condition | Warning |
|---|---|
| `ATLAS_IDENTITY_MODE=service` | `ATLAS_IDENTITY_MODE=service: every request reads Atlas as the account '<account>', whoever calls; Atlas and Ranger cannot tell callers apart` |
| `MCP_AUTH_ENABLED=false` | `MCP_AUTH_ENABLED=false: no caller is verified; anyone who reaches this server reads Atlas` |
| `MCP_AUTH_REQUIRED=false`, with authentication enabled | `MCP_AUTH_REQUIRED=false: a request without a valid token is served too` |
| `MCP_JWKS_URL` not https, with token verification on | `MCP_JWKS_URL=<url>: the keys that verify tokens are read over plain http, so anyone on the path could substitute them and mint accepted tokens; set an https MCP_JWKS_URL` |
| `ATLAS_TOKEN_EXCHANGE_VERIFY=false` in `jwt` mode | `ATLAS_TOKEN_EXCHANGE_VERIFY=false: the token endpoint's certificate is not verified, so the server cannot know whom it sends its client secret and the callers' tokens to; set true, or the path of a CA bundle` |
| `MCP_CALL_TIMEOUT_SECONDS=0` | `MCP_CALL_TIMEOUT_SECONDS=0: a tool call has no time budget` |
| Kerberos with an `http` address to another host (`service` mode) | `ATLAS_URL has an http address: Kerberos authenticates the account, but nothing authenticates Atlas or protects its answers without https` |
| `OTEL_PYTHON_TRACER_PROVIDER` names no installed provider | `OTEL_PYTHON_TRACER_PROVIDER names no installed tracer provider (no OpenTelemetry SDK provides it here): ignored, and the server emits no span` (start and `--check` only) |

The instructions then tell an agent how to read the catalogue in few calls
([The tools](tools.md#the-path-an-agent-follows)) and, when one of the tools of the default choice
is not exposed, list those that are.

## Checking a configuration

`akko-mcp-atlas --check` reads the configuration as the server would, prints the effective
settings without a secret, then every `WARNING:` and `PROBLEM:` line, and exits with status 2 if
a problem would stop the server from starting, 0 otherwise. It opens no port and, by default,
sends nothing to Atlas. With `--strict`, it also asks Atlas whether it is ready (as `/ready`
does) and exits 2 when Atlas does not answer as an active server:

```bash
akko-mcp-atlas --check
akko-mcp-atlas --check --strict
akko-mcp-atlas --version
```

## Audit and logs

The server writes two kinds of line to stderr: the audit, on the `mcp.audit` logger
([Audit](audit.md)), and the technical log of its other loggers. Over stdio, stderr is what the
host keeps; in a pod, it is what the cluster's collector reads. The server sends no line anywhere
itself.

### Log format

`MCP_LOG_FORMAT` chooses the format of every line.

- `text`, the default: `LEVEL:logger:message`. The audit line is the message of `mcp.audit`, so
  it comes out as `INFO:mcp.audit:{...}`.
- `json` writes every line as one JSON object, with nothing before it: `ts` (UTC, ISO 8601 with
  milliseconds), `level`, `logger`, then `msg` for a technical line, or the audit's fields at the
  top level. uvicorn's own lines take the same format. An exception that goes with a technical
  line is in `exc`, on the same line.

### Log levels

`MCP_LOG_LEVEL` (`INFO`) sets the level of the technical lines. The audit does not depend on it:
`mcp.audit` has a handler of its own, so that `WARNING` or `ERROR` never drops an audit line.

No level writes a query, a token or a value read: the server's own lines never carry them, and
the libraries that write request URLs, bodies or Kerberos exchanges (`httpx`, `httpcore`,
`httpx2`, `httpcore2`, `urllib3`, `spnego`, `sse_starlette`) never go below `WARNING`. The MCP
SDK's loggers follow `MCP_SDK_LOG_LEVEL` (`WARNING`): at `INFO` they write each MCP session id,
at `DEBUG` each request, arguments included. Raise it for a diagnosis only; `--check` says what
it then writes.

A failure to reach Atlas logs one line, `atlas unreachable`, word for word, at most once a
minute: the failures in between are counted in the next one (`atlas unreachable (12 more since
the last warning)`). An address that stops answering is logged once, by its position (`atlas address 2 of 2 in ATLAS_URL did not
answer in time`), never by its name.

### The client's address

Without `MCP_TRUSTED_PROXIES`, `client_ip` is the address of the peer of the TCP connection,
whatever `X-Forwarded-For` says. Behind an ingress, a router or a gateway, set
`MCP_TRUSTED_PROXIES` to their addresses, as CIDR. The server then reads `X-Forwarded-For` from
the right, skips the trusted proxies, and keeps the first address that is not one. The
`traceparent` header is read from a trusted proxy only.

### Telemetry

The server sends nothing to its publisher nor to any third party: it talks to Atlas, to the
identity provider (JWKS, token exchange), to the KDC with Kerberos, and, with `MCP_OTEL=on` only,
to the OpenTelemetry exporter its operator sets. Nothing else.

### OpenTelemetry

`MCP_OTEL` decides whether the server sends spans. It is `off` by default.

- **`off`**: no span leaves the server. The MCP SDK wraps every message in a span of its own,
  whose status may carry the message of an unexpected exception: the server removes it, so that
  nothing is sent even where the platform installs and configures an OpenTelemetry SDK. The
  audit line still reads the client's trace context.
- **`on`**: the server sends its own spans. It needs the `otel` extra
  (`pip install 'akko-mcp-atlas[otel]'`: the OpenTelemetry SDK and its OTLP/HTTP exporter, no
  gRPC); without it, the server refuses to start and `--check` says why. The standard variables
  set the exporter and the sampling: `OTEL_EXPORTER_OTLP_ENDPOINT` (or
  `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`), `OTEL_EXPORTER_OTLP_HEADERS`, `OTEL_SERVICE_NAME`
  (`akko-mcp-atlas` by default), `OTEL_RESOURCE_ATTRIBUTES`, `OTEL_TRACES_SAMPLER`. When the
  platform has already installed an SDK tracer provider, the server uses it.

With `on`, the server sends one `SERVER` span a request, named `{mcp.method.name} {tool}` for a
tool call (`tools/call describe_catalog_table`), with `mcp.method.name`, `mcp.protocol.version`,
`jsonrpc.request.id`, `gen_ai.operation.name` (`execute_tool`), `gen_ai.tool.name`,
`network.transport` (`tcp`, or `pipe` over stdio), `mcp.session.id` (the digest the audit
keeps), `akko.mcp_atlas.request_id`, `akko.mcp_atlas.identity_mode`, and on a failure
`error.type`, a code. Its parent is the trace the request belongs to, as the audit reads it.

A span never carries a message: its status is `ERROR` without a description, and no exception
event is recorded. It never carries a query, the arguments or the result of a tool, the subject,
the client id or the client's address. `akko.mcp_atlas.request_id` joins a span to the audit
line, which has them. No metric goes through OpenTelemetry: Prometheus reads `/metrics`.

### When the log output breaks

stderr is a pipe that the container runtime, or the host over stdio, reads. When it is no longer
read, the pipe fills. One thread of the server writes every line, so no call ever waits for it:

| What happens | `MCP_AUDIT_REQUIRED=false` (the default) | `MCP_AUDIT_REQUIRED=true` |
|---|---|---|
| nobody reads stderr | the calls are served; up to 8 MiB of lines wait, written in order once stderr is read again | within 5 seconds, every call is refused `audit_unavailable`, nothing reaches Atlas, `/ready` answers 503 |
| a write fails (disk full, stderr closed) | the same; the line is tried again every second | the same, at once |
| more than 8 MiB wait | the next lines are lost, counted in `mcp_atlas_audit_lines_dropped_total`, and their `seq` is missing | no call runs, so none is lost |
| stderr works again | nothing to do | the calls are served again, with no restart |

`/health` stays 200 in both cases: restarting the pod would not make its log read. Alert on
`mcp_atlas_audit_stalled`, 1 while the audit cannot be written.

## Health and metrics

These endpoints exist over the HTTP transports only, on the health port (`MCP_HEALTH_PORT`,
3001), which serves no tool and asks for no token.

- `/health` says whether the server still answers: it watches the event loop that serves the
  tools, and answers `503` with `{"status": "error", "reason": "stalled"}` once that loop has not
  run for 30 seconds. It never touches Atlas, so a liveness probe cannot kill the server because
  Atlas is slow.
- `/ready` asks `GET /api/atlas/admin/status` of each address of `ATLAS_URL` in turn, with the
  server's own account when it has a password or a Knox token (`service` mode), with none
  otherwise. `ACTIVE` is ready; `PASSIVE` (the standby of a high-availability pair) sends the
  probe to the next address. With an account, an `ACTIVE` address is asked
  `GET /api/atlas/admin/version` too: many Atlas servers answer the status without credentials,
  the version needs them, so a wrong password makes `/ready` fail with `atlas_auth_failed`. An
  address that asks for credentials the server does not send (Knox in front of the `jwt` mode, a
  Kerberos challenge) is reachable, and taken as ready: the probe
  cannot do more without a caller. The probe runs in a thread of its own, one at a time, waited
  for `MCP_READY_TIMEOUT_SECONDS` (3) at most; a failure is kept `MCP_READY_CACHE_SECONDS` (5), a
  success `MCP_READY_KEEP_SECONDS` (60), and a request Atlas served (a 2xx, never a refusal) for a
  tool since counts as a success. When it fails, `/ready` returns `503` with `{"status": "error", "reason": "<code>"}`,
  never what Atlas said:

  | Code | Meaning |
  |---|---|
  | `atlas_passive` | every address answered, none as `ACTIVE` |
  | `atlas_unavailable` | an answer other than 200, or no status in it |
  | `atlas_auth_failed` | Atlas refused the service account (401 or 403), or the account is held after a 401 |
  | `atlas_tls_failed` | the TLS handshake failed (certificate, CA bundle) |
  | `atlas_timeout` | no answer within `MCP_READY_TIMEOUT_SECONDS` |
  | `atlas_unreachable` | a name that does not resolve, a connection refused |
  | `atlas_error` | anything else |
  | `atlas_doas_unchecked` | `impersonation` mode: Atlas answers, but has not yet answered the check of `doAs` (an Atlas that answers nothing reads `atlas_unreachable`) |
  | `atlas_doas_refused` | `impersonation` mode: Atlas answered the check, and does not honour `doAs` |
  | `audit_unavailable` | with `MCP_AUDIT_REQUIRED=true`, while the audit cannot be written |

  The exception goes to the server's log once each time the reason changes, and so does the
  return to ready.

  **A refused account is held.** A wrong password sent again by each probe and each tool call
  would lock the account in the directory behind Atlas (an LDAP or Active Directory lockout
  policy counts failed binds). After a `401` to a request sent with the server's own account
  (Basic or a Knox token), the server sends nothing with that account: 60 seconds the first time,
  then twice as long after each new refusal, up to 15 minutes. The tools answer `refused` without
  asking Atlas, `/ready` answers `atlas_auth_failed`, and `mcp_atlas_account_held` is 1. When the
  hold ends, one request alone tries the account (it waits `ATLAS_TIMEOUT_SECONDS` at most); any
  answer that proves the account was authenticated releases it: a 2xx, or a 4xx other than 401
  and 407 (a 403 or a 404 to the trial included). A change of the secret's file (`ATLAS_PASSWORD_FILE`,
  `ATLAS_KNOX_TOKEN_FILE`, a rotated Kubernetes Secret) releases it at once, so a corrected
  password is tried without waiting. A secret given in a plain variable only changes with a
  restart. The log says it once, at `ERROR`: `atlas refused the server's account (401): check
  ATLAS_USER and its password, or the Knox token`. A `403` does not hold the account: Atlas
  authenticated it, and refuses an object or a caller's `doAs`. Kerberos and the `jwt` mode have
  no such account to hold.

  **Ready does not mean served.** Two cases leave `/ready` ready while the tools fail, and were
  seen behind a Knox gateway in front of an Atlas 2.1 shipped in a Hadoop distribution:

  - `jwt` mode behind Knox: the probe sends no credentials, Knox answers `401` before it asks
    Atlas, and `401` is taken as reachable. Atlas stopped, or Knox unable to reach it, still
    reads as ready; the tool calls answer `unavailable`.
  - a service account Atlas authenticates but refuses (`403` on the entities, no role in its
    authorization policy): the status and version answer `200`, the account is not held, and
    the tool calls answer `permission`.

  `/ready` says the path to Atlas answers, not that the calls succeed. To see these cases, watch
  `mcp_atlas_requests_total` with `outcome="unavailable"` and `outcome="refused"` against
  `outcome="ok"`, and `mcp_atlas_tool_calls_total{outcome="error"}`; per call, the audit
  `tool_call` lines with `"ok": false` and `error` `AtlasUnavailable` (the kind `unavailable`
  the tool answers), `AtlasRefused` or an Atlas code `ATLAS-403-...` (the kind `permission`).
  Alert on a rise of those, not on `/ready` alone.
- `/metrics` exposes, in the Prometheus format:

  | Metric | Labels | What it counts |
  |---|---|---|
  | `mcp_atlas_requests_total` | `outcome`: `ok`, `not_found`, `bad_request`, `refused`, `too_large`, `unavailable` | requests sent to Atlas for the tools |
  | `mcp_atlas_request_duration_seconds` | | latency of a request to Atlas, every address tried included |
  | `mcp_atlas_failovers_total` | | requests another address of `ATLAS_URL` took over |
  | `mcp_atlas_token_exchanges_total` | `result`: `cached`, `exchanged`, `refused`, `failed` | tokens for Atlas the `jwt` mode had |
  | `mcp_atlas_tool_calls_total` | `tool`, `outcome`: `ok`, `error`, `timeout`, `cancelled`, `refused` | tool calls, from their audit lines |
  | `mcp_atlas_tool_call_duration_seconds` | `tool` | duration of a tool call (buckets from 0.01 to 300 s) |
  | `mcp_atlas_tool_call_rows` | `tool` | items a call returned (1, 10, 100, 1000, 10000) |
  | `mcp_atlas_tool_answers_truncated_total` | `tool`, `reason`: `limit`, `bytes` | tool answers cut, by a bound of the tool or by their size |
  | `mcp_atlas_tool_calls_in_flight` | | tool calls running in the process |
  | `mcp_atlas_request_refusals_total` | `reason` | requests refused before any tool ran, by the reason of their audit line, `request_header_timeout` included |
  | `mcp_atlas_ready_checks_total` | `result` | readiness probes, `ready` or the code |
  | `mcp_atlas_account_held` | | 1 while the server's account is held after a 401, 0 otherwise |
  | `mcp_atlas_jwks_fetches_total` | `result`: `ok`, `failed` | reads of the JWKS |
  | `mcp_atlas_jwks_up` | | 0 after a failed read of the JWKS, 1 after a good one |
  | `mcp_atlas_trace_context_invalid_total` | | `traceparent` values ignored as not valid |
  | `mcp_atlas_audit_lines_total` | `event` | audit lines written |
  | `mcp_atlas_audit_write_failures_total` | | audit lines whose first write failed |
  | `mcp_atlas_audit_lines_dropped_total` | | audit lines lost |
  | `mcp_atlas_audit_stalled` | | 1 while the audit cannot be written |
  | `mcp_atlas_build_info` | `version`, `identity_mode`, `transport` | 1 |

  `tool` is a tool the server exposed at start, a plugin's included, or `other`. No label names
  a caller, an application, an entity or a value: per caller, read the audit lines. The readiness
  probe's own requests are not counted in `mcp_atlas_requests_total`.

## Several instances and a clean stop

With `MCP_STATELESS_HTTP=true` (the default), streamable HTTP serves each request on its own,
without a session: any replica answers any client, and no affinity is needed. With `false`, or
with `sse`, a session lives in one process, and a client of a 2025 revision needs an affinity to
one replica; a request that names a session another replica holds is answered `404`
(`session_invalid`).

On SIGTERM, over HTTP, the server keeps serving for `MCP_SHUTDOWN_DELAY_SECONDS` (5), each answer
closing its connection, so that the load balancer and the clients move to the other replicas;
then the calls in flight have `MCP_SHUTDOWN_TIMEOUT_SECONDS` (the call budget, 60 by default) to
end, after which their Atlas requests are cancelled and the server exits, writing its
`server_stop` line. Give the pod a `terminationGracePeriodSeconds` above the sum. Over stdio,
SIGTERM and Ctrl+C cancel the calls in flight at once.

Each replica keeps its own rate-limit buckets, its own exchanged tokens and its own JWKS cache.
`MCP_MAX_CONCURRENT_CALLS` (32) bounds the calls of one process, `ATLAS_MAX_CONCURRENT_REQUESTS`
(16) its requests to Atlas; one answer of Atlas is held in memory up to
`ATLAS_MAX_RESPONSE_BYTES` (4 MiB) while it is shaped, so size the memory of a pod for the
requests it runs at once.

## Upgrading

[CHANGELOG.md](../../CHANGELOG.md) says what each release changes.

From 0.1.0 to 0.2.0, every setting keeps its name. Two things to check:

- `get_relationship` is no longer exposed by default. If an agent uses it, set
  `MCP_TOOLS=get_relationship` (chart: `server.tools`).
- A server that chooses its tools by group (`MCP_TOOLSETS`) gains those added to the group:
  `get_catalog_overview` in `search`; `get_entities`, `list_catalog_tables` and
  `describe_catalog_tables` in `entity`. `MCP_EXCLUDE_TOOLS` leaves one out. The counts of
  `get_catalog_overview` include entities the caller may not read, but leave out the types whose
  definition the caller may not read.
