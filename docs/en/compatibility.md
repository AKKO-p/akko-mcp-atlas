# Compatibility

**English** · [Français](../fr/compatibility.md)

## Supported versions

| | Supported |
|---|---|
| Python | 3.12, 3.13 (tested on both) |
| Apache Atlas | 2.1 and 2.3, tested (see below); 2.2 and 2.4 serve the same REST v2 API, untested |
| Apache Knox | optional; tested against Knox 1.3 as a Hadoop distribution ships it (see below) |
| Apache Atlas API | REST v2 (`/api/atlas/v2/...`) and `admin/version`, `admin/status`, `admin/metrics`; `GET` only |
| Identity providers | any OIDC provider that publishes a JWKS; OAuth 2.0 Token Exchange (RFC 8693) for the default `jwt` mode, such as Keycloak's standard token exchange |
| Kerberos | MIT Kerberos, through `pyspnego` (the `kerberos` extra), for `impersonation` and a Kerberos service account |
| MCP | transports `streamable-http`, `sse` and `stdio`, through the official `mcp` SDK 2.x |
| Models | any: the server never talks to a model |

## What has been tested, and what has not

Only what was run against a real Atlas is listed as tested. The rest follows the documented API
of Atlas and Knox, and is to be checked on your cluster before you rely on it. The checks of
`integration/cluster/` (an Atlas you run) and `integration/kerberos/` (a Kerberized Atlas the run
starts) are replayed by their `run.sh`, whose header says what to give it.

| Setup | State |
|---|---|
| `service` mode, Basic, direct to Apache Atlas 2.3.0 (container) | tested by the nightly integration (`integration/`): the eighteen default tools, `/ready`, the audit |
| `service` mode, Basic, direct to an Atlas 2.1 shipped in a Hadoop distribution (TLS) | tested by hand: the tools, `/ready`, `--check --strict` |
| `service` mode, Basic, to a running Atlas 2.1 shipped in a Hadoop distribution (plain http, through a loopback relay) | tested by `integration/cluster/`: the tools, `/ready`, the account held after a `401` and released when its secret file changes, the limits per caller and per pod, the audit against its schema, `X-Request-Id` |
| `jwt` mode, token exchange with Keycloak | the exchange is tested by the nightly integration; the integration has no Knox, so Atlas refuses the exchanged token, as expected |
| `jwt` mode through a Knox topology that accepts a Bearer JWT | tested (`integration/knox/`): Knox 1.3 of a Hadoop distribution, its JWT provider reading Keycloak's JWKS, in front of a Kerberized Atlas 2.1 (SPNEGO and `doAs`); one user reads, another is refused by Atlas, the audit names each; a token of another issuer, without the audience or expired is refused; a wrong CA, Atlas stopped behind Knox, each with its `/ready` code |
| `service` mode through a Knox topology for API clients (Basic) | tested (`integration/knox/`), same setup: the tools, a 401 of Knox (`atlas_auth_failed`, the account held), a 403 of Atlas, Atlas stopped (`atlas_unavailable`) |
| `impersonation` mode through Knox | not applicable: Knox's API topologies take a password or a JWT, not SPNEGO, and Knox replaces the `doAs` a client sends with its own (checked by `integration/knox/`); use it direct to Atlas |
| `impersonation` mode (Kerberos and `doAs`), direct to a Kerberized Apache Atlas 2.3.0 and to a Kerberized Atlas 2.1 shipped in a Hadoop distribution (containers, loopback) | tested by `integration/kerberos/`: `doAs` honoured (each caller served as themself), not honoured (no proxy-user rule, a user the rule leaves out) and a refused keytab (no start), Atlas silent (up, not ready), Atlas late (ready once it answers), the audit |
| the chart on OpenShift 4.22, SCC `restricted-v2`, UBI 9 image built in the project | tested by `integration/helm/openshift.sh`: the pod runs, not as root, `/health` 200, and fail-closed with no Atlas to reach (`/ready` 503 `atlas_unreachable`, the MCP port 401 without a token); not yet connected to an Atlas on OpenShift |
| Apache Atlas 2.2 and 2.4 | not tested |

## Addresses

`ATLAS_URL` is the base address; the server adds `/api/atlas/...`.

| Path to Atlas | `ATLAS_URL` | Notes |
|---|---|---|
| through Knox | `https://<knox>:8443/gateway/<topology>/atlas` | the Knox topology made for API clients, which takes Basic credentials (or a token), never one with single sign-on (see below); the `jwt` mode needs it to accept a Bearer JWT from your identity provider |
| direct, TLS | `https://<host>:21443` | Atlas's default TLS port; a distribution may use another: take the one your Atlas listens on |
| direct, plain | `http://<host>:21000` | Atlas's default port; accepted for `service` without a password or token, for Kerberos with a warning, and for any mode on a loopback address |
| high availability | two addresses, comma-separated | the passive server's redirect to the active one is followed; a silent address is set aside |

**A Knox topology for browsers does not serve this server.** A topology with single sign-on
answers a request without a browser session with a redirect to its
login page. The server never follows a redirect out of `ATLAS_URL`: each call answers
`permission` (`atlas redirected outside ATLAS_URL`), and `/ready` answers `atlas_unavailable`.
Point `ATLAS_URL` at the topology made for API clients, and check that
it exposes Atlas: a topology without the `ATLAS` (or `ATLAS-API`) service answers 404 under
`/atlas`. A quick check from the server's network, with the account's password read from the
prompt:

```bash
curl -s -o /dev/null -w '%{http_code}\n' -u "$ATLAS_USER" \
  https://<knox>:8443/gateway/<api-topology>/atlas/api/atlas/admin/version
# 200: the topology exposes Atlas and takes the account; 401: the account; 302: an SSO topology;
# 404: the topology does not expose Atlas
```

## What each mode needs

| Mode | From Atlas and Knox | From the identity provider |
|---|---|---|
| `jwt` | Knox (or an Atlas) that verifies a Bearer JWT: its signature, its issuer, its audience, and the user claim it reads. Check the JWT provider of the topology on your Knox version | token exchange for this server's confidential client, with the audience Knox accepts |
| `impersonation` | Kerberos on Atlas, and `atlas.proxyuser.<principal>.hosts`, `.users`, `.groups` in `atlas-application.properties` for the server's principal. Atlas honours `doAs` only on a Kerberos request, as its code reads: verify it on the target cluster | tokens issued for this server, with a user claim that holds the login Atlas knows |
| `service` | one account with read rights in Ranger | tokens issued for this server, unless authentication is off |

## MCP hosts and models

The tools' schemas hold strings, integers, booleans, enumerations and lists of strings, without
`anyOf`: models that handle `anyOf` badly, Mistral's among them, call them as written. Each
answer is JSON sent once, as text, without a structured copy, so that the model reads it once.
Hosts that send `clientInfo` are named in the audit (`mcp_client`); hosts of the 2026-07-28
revision declare it in every request.

## What 0.2.0 does not do

- No write: classifying, assigning terms and editing descriptions are planned for a later
  release, off by default ([Design](design.md#4-second-phase-writing)). `MCP_READ_ONLY=false` is
  refused.
- No Atlas v1 API, no export or import. The bulk endpoint of entities is read (`GET`), never written.
- No session with Atlas: every request authenticates on its own.
