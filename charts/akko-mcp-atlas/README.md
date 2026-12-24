# akko-mcp-atlas Helm chart

Installs the read-only MCP server for Apache Atlas on Kubernetes or OpenShift. Each request
reads the catalogue as the verified caller; the server's own documentation is in the
[repository's README](../../README.md).

The defaults are the safe ones:

- transport `streamable-http`, endpoint `/mcp`;
- the door on: every caller's bearer token is verified against the identity provider's JWKS,
  and a request without a valid token is refused with `401`;
- identity mode `jwt`: the caller's token is exchanged (RFC 8693) for a token issued for Atlas
  (Knox's JWT provider, or Atlas itself), so Atlas and Ranger decide what the caller reads;
- a pod that runs as a non-root user (uid 10001), with a read-only root filesystem, no
  capability, no privilege escalation and the `RuntimeDefault` seccomp profile; on OpenShift the
  user is left to the `restricted-v2` SCC;
- no secret in a ConfigMap, in the values or in an environment variable: the chart mounts the
  keys of an existing Secret (`existingSecret`) and the keytab's Secret read-only, mode `0440`,
  and the server reads each one from its file (`*_FILE`), again when the Secret is rotated;
- `/health` (liveness and startup, never touches Atlas) and `/ready` (readiness: one address of
  `atlas.urls` answers `ACTIVE` to `GET admin/status`) on the health port, 3001;
- a `terminationGracePeriodSeconds` computed from `shutdown` so that a call in flight ends, or
  is cancelled and audited, before the pod is killed.

`helm template` and `helm install` refuse a setting that cannot work, the ones the server would
refuse at start included, with a message that names the value to change: no `atlas.urls`, an
`http` address in `jwt` or `impersonation` mode or with a password or a Knox token, a door that
requires tokens it cannot verify, a mode that names callers with the door off, a missing JWKS
URL or issuer, a resource URL whose path is not the transport's endpoint, Kerberos without a
principal or a keytab, a NetworkPolicy that would cut the server off, and others.
`values.schema.json` refuses a value the chart does not know.

A setting that works but leaves something open renders, and NOTES says, one line each, the
risk and the safe setting: the door off (`service` mode), a JWKS over `http`, a NodePort or
LoadBalancer Service, Kerberos over `http` or without a `krb5.conf`, an `extraEnv` entry that
overrides a variable the chart manages, several replicas without a disruption budget.

## Install

### `jwt` (the default): each caller, by token exchange

Create the Secret first; it holds the token exchange client's secret. `read -rs` reads it
without showing it, so it stays out of your shell history:

```bash
read -rs SECRET
kubectl create secret generic mcp-atlas-credentials \
  --from-literal=token-exchange-client-secret="$SECRET"
```

```yaml
atlas:
  urls: [https://knox.example.internal:8443/gateway/default/atlas]
  tokenExchange:
    url: https://idp.example.com/realms/data/protocol/openid-connect/token
    clientId: akko-mcp-atlas
    audience: atlas
  clusters: {lakehouse: primary}       # describe_catalog_table resolves lakehouse.schema.table
auth:
  jwksUrl: https://idp.example.com/realms/data/protocol/openid-connect/certs
  issuer: https://idp.example.com/realms/data
  audience: akko-mcp-atlas
  resourceUrl: https://mcp-atlas.example.com/mcp
  userClaim: preferred_username
existingSecret:
  name: mcp-atlas-credentials
```

```bash
helm install mcp-atlas ./charts/akko-mcp-atlas -f my-values.yaml
kubectl rollout status deployment/mcp-atlas-akko-mcp-atlas
```

### `impersonation`: the server's Kerberos account and `doAs`

Atlas honours `doAs` for a proxy user (`atlas.proxyuser.<name>.*` in `atlas-application.properties`)
that authenticates with Kerberos. The keytab and the realm's `krb5.conf` come from a Secret and a
ConfigMap:

```bash
kubectl create secret generic mcp-atlas-keytab --from-file=keytab=mcp-atlas.keytab
kubectl create configmap krb5-conf --from-file=krb5.conf=/etc/krb5.conf
```

```yaml
atlas:
  urls: [https://atlas-1.example.internal:21443, https://atlas-2.example.internal:21443]
  identityMode: impersonation
  impersonationCheckUser: mcp-atlas-check
  kerberos:
    principal: mcp-atlas@EXAMPLE.ORG
    keytabSecret: {name: mcp-atlas-keytab}
    krb5ConfigMap: krb5-conf
auth:
  jwksUrl: https://idp.example.com/realms/data/protocol/openid-connect/certs
  issuer: https://idp.example.com/realms/data
  audience: akko-mcp-atlas
  userClaim: preferred_username
```

### `service`: one account for every caller

`atlas.auth` is `basic` (`atlas.user`, and the key `atlas-password` of `existingSecret`), `knox`
(the key `knox-token`) or `kerberos` (as above). Atlas and Ranger then see one account, whoever
calls; NOTES says so.

## Values

Every value is commented in [values.yaml](values.yaml); the main ones:

| Value | Variable | Default |
| --- | --- | --- |
| `atlas.urls` | `ATLAS_URL` (comma-separated, high availability) | required |
| `atlas.identityMode` | `ATLAS_IDENTITY_MODE` | `jwt` |
| `atlas.auth` | `ATLAS_AUTH` (`service` mode) | `basic` |
| `atlas.user` | `ATLAS_USER` | |
| `existingSecret.keys.atlasPassword` | `ATLAS_PASSWORD_FILE` | `atlas-password` |
| `existingSecret.keys.knoxToken` | `ATLAS_KNOX_TOKEN_FILE` | `knox-token` |
| `existingSecret.keys.tokenExchangeClientSecret` | `ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET_FILE` | `token-exchange-client-secret` |
| `atlas.impersonationCheckUser` | `ATLAS_IMPERSONATION_CHECK_USER` (`impersonation`, required) | |
| `atlas.kerberos.principal` | `ATLAS_PRINCIPAL` | |
| `atlas.kerberos.keytabSecret` | `ATLAS_KEYTAB` (mounted file) | |
| `atlas.kerberos.spn` | `ATLAS_SPN` | `HTTP@<host>` |
| `atlas.kerberos.krb5ConfigMap` | `KRB5_CONFIG` (mounted file) | |
| `atlas.clusters` | `ATLAS_CLUSTERS` (JSON) | `{}` |
| `atlas.tableTypes` | `ATLAS_TABLE_TYPES` | `hive_table,iceberg_table` |
| `atlas.catalogTableTypes` | `ATLAS_CATALOG_TABLE_TYPES` (JSON) | `{}` |
| `atlas.timeoutSeconds`, `atlas.connectTimeoutSeconds` | `ATLAS_TIMEOUT_SECONDS`, `ATLAS_CONNECT_TIMEOUT_SECONDS` | 10, 2 |
| `atlas.maxConcurrentRequests`, `atlas.maxResponseBytes` | `ATLAS_MAX_CONCURRENT_REQUESTS`, `ATLAS_MAX_RESPONSE_BYTES` | 16, 4 MiB |
| `atlas.proxy` | `ATLAS_PROXY` | |
| `atlas.tokenExchange.*` | `ATLAS_TOKEN_EXCHANGE_*` | |
| `ca.configMap`, `ca.secret` | `ATLAS_CA_BUNDLE`, `ATLAS_TOKEN_EXCHANGE_VERIFY`, `SSL_CERT_FILE` | |
| `auth.*` | `MCP_AUTH_*`, `MCP_JWKS_URL`, `MCP_OIDC_*`, `MCP_RESOURCE_URL`, `MCP_JWT_*` | door on |
| `server.toolsets`, `server.tools`, `server.excludeTools` | `MCP_TOOLSETS`, `MCP_TOOLS`, `MCP_EXCLUDE_TOOLS` | every tool |
| `limits.*` (call limits) | `MCP_MAX_CONCURRENT_CALLS*`, `MCP_RATE_LIMIT_*`, `MCP_CALL_TIMEOUT_SECONDS` | see [Call limits](#call-limits) |
| `limits.*` (answer sizes) | `MCP_SEARCH_*`, `MCP_LINEAGE_*`, `MCP_MAX_RESULT_BYTES`... | the server's |
| `shutdown.*`, `terminationGracePeriodSeconds` | `MCP_SHUTDOWN_*` | computed, 77 s |
| `serviceMonitor.enabled` | a Prometheus Operator ServiceMonitor for `/metrics` | `false` |
| `networkPolicy.enabled` | ingress and egress limited to the peers named | `false` |
| `autoscaling.enabled`, `podDisruptionBudget.enabled` | HPA, PDB | `false` |
| `resources` | requests and limits | 100m / 256Mi, limits 1 CPU / 1Gi |

## Call limits

Every tool call goes through the same gate in the pod, in this order: the caller's and the
application's rate, then a slot among the calls at once. A refused call runs nothing and sends
nothing to Atlas. The agent receives an MCP tool error (`isError: true`, inside an HTTP `200`)
whose text is `{"error", "kind", "hint", "retry_after_seconds"}`; the audit writes one line
`event: refused` with the reason; `mcp_atlas_request_refusals_total{reason=...}` counts it.

| Value | Variable | Default | Past it | `kind`, `retry_after_seconds` | Audit `reason`, metric label |
| --- | --- | --- | --- | --- | --- |
| `limits.maxConcurrentCalls` | `MCP_MAX_CONCURRENT_CALLS` | 32 | refused at once, never queued | `busy`, 2 | `busy` |
| `limits.maxConcurrentCallsPerCaller` | `MCP_MAX_CONCURRENT_CALLS_PER_CALLER` | 4 (0: off) | that caller only is refused | `busy`, 2 | `caller_busy` |
| `limits.rateLimitCallerPerMinute`, `limits.rateLimitCallerBurst` | `MCP_RATE_LIMIT_CALLER_PER_MINUTE`, `MCP_RATE_LIMIT_CALLER_BURST` | 600, 60 (0: off) | refused | `rate_limited`, seconds until one more call passes | `rate_limited` |
| `limits.rateLimitClientPerMinute`, `limits.rateLimitClientBurst` | `MCP_RATE_LIMIT_CLIENT_PER_MINUTE`, `MCP_RATE_LIMIT_CLIENT_BURST` | 0 (off), 600 | refused | `rate_limited`, as above | `rate_limited` |
| `limits.callTimeoutSeconds` | `MCP_CALL_TIMEOUT_SECONDS` | 60 | the call is cancelled | `time_budget` | a `tool_call` line, `error_code: time_budget` |
| `atlas.maxConcurrentRequests` | `ATLAS_MAX_CONCURRENT_REQUESTS` | 16 | the request waits for a slot, within the call's budget | none | none |

The caller is the verified subject of the token (`auth.userClaim`); in `service` mode, a call
without one counts as `atlas.user`. The application is the verified `client_id`; its limit is off
by default because every user of one desktop host may share it. `mcp_atlas_tool_calls_in_flight`
shows the slots in use.

**Every one of these limits is per pod.** With N replicas, a caller may make N times the rate and
run N times its share of calls at once, and a restarted pod starts with full buckets. They are the
last line of defence, kept in memory with no shared store. A quota for the whole service, per
identity, belongs to the gateway in front of the server, keyed on the verified token subject:
[Security](../../docs/en/security.md#a-limit-for-the-whole-service-in-the-gateway) has an Envoy
example.

### Sizing

- **Callers at once.** `maxConcurrentCalls / maxConcurrentCallsPerCaller` callers can each run
  their full share at once: 32 / 4 = at least 8 callers on each pod, more when most of them run
  one call at a time. Raise `maxConcurrentCalls` for more callers, not the share: a share above
  4 lets one agent that fans out its calls crowd the others out.
- **Atlas.** A call waits for one of the `atlas.maxConcurrentRequests` slots before each Atlas
  request, within its budget. Keep `maxConcurrentCalls` near twice `maxConcurrentRequests` (32
  and 16): calls between two requests, or shaping an answer, leave room for the others. Atlas
  sees at most `replicas x atlas.maxConcurrentRequests` requests at once (6 x 16 = 96 with
  [ci/production-values.yaml](ci/production-values.yaml)); size that against what Atlas serves.
- **Memory** follows `atlas.maxConcurrentRequests`, not the calls: see [Memory](#memory). Raise
  `resources` with it.
- **Rate.** The caller's rate (600 a minute, 60 at once) stops a runaway agent and leaves room for
  an agent that explores. With a gateway limit, keep the pod's at or above the gateway's, so that
  the pod's binds only when the gateway is bypassed or down.

## Memory

A pod needs about 150 MiB, plus, at the peak, `atlas.maxConcurrentRequests` answers of
`atlas.maxResponseBytes` held at once, each about 6 times its size once parsed: 16 x 4 MiB x 6 =
384 MiB with the defaults, some 550 MiB in all. The default limit (1Gi) covers it; raise
`resources.limits.memory` with either setting, and set `resources.requests.memory` near the peak
in production ([ci/production-values.yaml](ci/production-values.yaml): 576Mi, two to six
replicas, a disruption budget).

## NetworkPolicy

With `networkPolicy.enabled`, egress to Atlas goes to the peers of `networkPolicy.egress.atlas.to`
on the ports of `atlas.urls` (of `atlas.proxy` when it is set): the port each address names, else
443 for https and 80 for http. `https://knox.example.internal:8443/gateway/default/atlas` opens
8443, `https://atlas.example.internal:21443` opens 21443. Set `networkPolicy.egress.atlas.ports`
only when the pods behind the address listen on another port (a Service that maps 443 to 21443, list both:
a NetworkPolicy matches the pod's port), or for a sidecar on a loopback address; the render
fails if that list leaves out a port of the addresses.

## Clean stop

On SIGTERM the server keeps answering `shutdown.delaySeconds` while the pod leaves the
endpoints, then gives the calls in flight the shutdown timeout (`shutdown.timeoutSeconds`, else
`limits.callTimeoutSeconds`, 60 by default), then cancels them and writes their audit lines.
`terminationGracePeriodSeconds: null` computes the grace period: delay + shutdown timeout + 2 s
for the cancels + `shutdown.marginSeconds`, 77 s with the defaults.

## Tests

`helm test` runs a pod with the server's image, environment and mounts: it calls `/health` and
`/ready` through the health Service, then `akko-mcp-atlas --check`, which exits 2 when the
server would refuse to start.

```bash
helm test mcp-atlas --logs
```

The values of `ci/` are the ones CI renders, lints and validates against the Kubernetes schemas
(`helm lint --strict`, `kubeconform`, `ct lint`).
