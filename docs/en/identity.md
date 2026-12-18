# Identity

**English** · [Français](../fr/identity.md)

## How it works

```mermaid
flowchart LR
    Host["MCP host<br/>(Claude, Cursor, VS Code, an agent)"]
    IdP["Identity provider<br/>(OIDC, JWKS, token exchange)"]
    Server["akko-mcp-atlas"]
    Knox["Knox<br/>(topology)"]
    Atlas["Apache Atlas"]
    Ranger["Ranger<br/>(Atlas policies)"]

    Host -- "1. tool call + Bearer token<br/>(audience: this server)" --> Server
    Server -. "2. verify signature, issuer,<br/>audience, expiry (JWKS)" .-> IdP
    Server -. "3. exchange it for a token<br/>whose audience is Knox (RFC 8693)" .-> IdP
    Server -- "4. GET /api/atlas/v2/..., with that token" --> Knox
    Knox -- "5. verified user" --> Atlas
    Atlas -- "6. may this user read this?" --> Ranger
    Atlas -- "7. what that user may read" --> Server
    Server -- "8. bounded, cleaned answer" --> Host
```

The host calls a tool with the user's access token. The server verifies the token: its
signature against the identity provider's JWKS, its issuer, an audience that names this server,
and its expiry. It refuses a request without a valid token with `401`, and it also refuses a token
issued for Atlas. The server then validates the tool's arguments and sends Atlas `GET` requests
only, under the identity mode that `ATLAS_IDENTITY_MODE` names. Atlas, and Ranger behind it,
decide what that identity may read.

| Mode | Who Atlas sees | How Atlas knows | When to use it |
|---|---|---|---|
| `jwt` (default) | the caller | a token that the server obtained by token exchange (RFC 8693), sent as `Authorization: Bearer`; Knox verifies it | the identity provider supports OAuth 2.0 Token Exchange and Knox accepts its tokens |
| `impersonation` | the caller | the server's own Kerberos principal and keytab, with `doAs=<caller>` on each request; Atlas allows it as a proxy user | the identity provider cannot exchange tokens, and the server can hold a keytab |
| `service` | one account, the same for every caller | Basic (`ATLAS_USER`), a Knox token, or Kerberos | only when named: one identity for everyone, announced at start and to every host |

In every mode, the caller's own token never reaches Atlas: the MCP authorization specification
forbids passing it on ("token passthrough"). In `jwt` mode the server sends it to the identity
provider's token endpoint (`ATLAS_TOKEN_EXCHANGE_URL`), and only there; the other modes send it
nowhere. The caller's name comes from their verified token (`MCP_JWT_USER_CLAIM`), never from an
argument of a tool or from a header. A call with no verified caller in `jwt` or `impersonation`
is refused with an error of `kind` `permission`: it would otherwise run as the server's account.
The server refuses to start in these two modes when token verification is off.

Whatever the mode, the server keeps no cookie. An Atlas session (`ATLASSESSIONID`) names one
user: kept, it would serve the next caller as the user of the session, whatever their token or
their `doAs`. Each request therefore authenticates on its own.

## Each user with their own rights (`jwt`, the default)

The caller's token is issued for this server: its audience is `MCP_OIDC_AUDIENCE` (or
`MCP_RESOURCE_URL`). The server exchanges it at the identity provider for a token whose audience
is `ATLAS_TOKEN_EXCHANGE_AUDIENCE`, keeps that token in memory until 30 seconds before it
expires, and sends it to Atlas as `Authorization: Bearer`. The server holds no account of its own
for Atlas: a password, a Knox token or a keytab is a startup error in this mode, and so is an
`http` address of `ATLAS_URL` to another host. Token verification refuses a token whose audience
is the one requested for Atlas, and the server refuses to start with a configuration that would
accept one.

On the identity provider, give this server a confidential client that may exchange tokens, and
make the audience Knox accepts available to it. With Keycloak:

- enable *Standard token exchange* on the server's client;
- add an audience mapper for the Knox (or Atlas) client to the server's client;
- on the clients of your MCP hosts, add the server's client to the audience of the tokens they
  get (with an audience mapper too);
- map the user name Atlas and Ranger know into the claim the server reads, and into the claim
  Knox reads.

On the Knox side, the topology that exposes Atlas must accept a Bearer JWT from your identity
provider: its JWT federation provider verifies the signature (against the provider's public key
or JWKS), the issuer and the audience you request, and passes the user it names to Atlas. How
this is configured depends on your Knox version and on how it is managed: check it on your
cluster. Knox 1.3 as a Hadoop distribution ships it cannot take a password and a JWT in one
topology (its JWT provider refuses a request without a token, and its Basic provider knows no
token): the JWT goes to a topology of its own, next to the one that takes Basic.
[`integration/knox/`](../../integration/knox/) runs the server through such a pair of topologies,
in front of a Kerberized Atlas 2.1. Without Knox, an Atlas that verifies Bearer tokens
itself is needed for this mode.

The [`integration/`](../../integration/) folder holds a Keycloak realm and an Atlas, run together.
`/ready` probes Atlas without credentials in this mode, since the server has no identity of its
own (see [Operations](operations.md#health-and-metrics)).

## The user claim

The server reads the user from `sub` by default (`MCP_JWT_USER_CLAIM`). Keycloak puts a UUID in
`sub`, which Atlas's and Ranger's policies do not know: set
`MCP_JWT_USER_CLAIM=preferred_username` on the server. Entra ID, Okta and Dex also put an opaque
value in `sub`; name the claim that holds the login your directory and Ranger know. The server
refuses a token without that claim and never falls back to another one. It accepts RS256
signatures by default (`MCP_JWT_ALGORITHMS`).

In `impersonation` mode the name is sent in `doAs`: it must match `[A-Za-z0-9._@-]`, 1 to 256
characters (a Kerberos-style `user@REALM` included). A name with any other character is refused
with an error of `kind` `permission`, before anything is sent.

### Behind Knox: the same claim on both sides

In the `jwt` mode behind Knox, two settings read the user from a token, and both default to
`sub`. The server reads the caller's token: it is the `subject` and the `atlas_user` of its
audit, and the key of its per-caller limits. Knox reads the exchanged token: it is the user it
passes to Atlas (`doAs`), the one Atlas's audit and Ranger see. **They must name the same
claim.**

| Side | Chart value | Setting | Provider that puts the login in `sub` | Keycloak by default (a UUID in `sub`) |
|---|---|---|---|---|
| this server | `auth.userClaim` | `MCP_JWT_USER_CLAIM` | empty (default `sub`) | `preferred_username` |
| Knox, the JWT topology | `knox.token.principal.claim` of the `JWTProvider` | `knox.token.principal.claim` | `sub` (default) | `preferred_username` |

Changing the claim takes these two values only. When they differ, nothing refuses the call and
the two audits name two different users. Seen behind Knox 1.3, with a default Keycloak, the
server on `sub` and Knox on `preferred_username`: the server writes the UUID as `subject` and
as `atlas_user`, while Atlas serves and audits the request as `alice_admin`. The server's audit
no longer says whom Atlas served, and the per-caller limits apply to another identity than the
rights.

## Without token exchange (`impersonation`)

When the identity provider cannot exchange tokens, the server reaches Atlas with its own Kerberos
account, and asks Atlas to serve each request as the verified caller:

```bash
export ATLAS_IDENTITY_MODE=impersonation
export ATLAS_AUTH=kerberos
export ATLAS_PRINCIPAL=mcp-atlas/mcp.example.com@EXAMPLE.COM
export ATLAS_KEYTAB=/etc/security/keytabs/mcp-atlas.keytab
export ATLAS_IMPERSONATION_CHECK_USER=mcp-atlas-check
export ATLAS_URL=https://atlas.example.com:21443
```

Each request carries `doAs=<caller>` in its query. Atlas must allow the server's principal to act
as a proxy user, in `atlas-application.properties`, with the short name the principal maps to:

```text
atlas.proxyuser.mcp-atlas.hosts=mcp.example.com
atlas.proxyuser.mcp-atlas.users=*
atlas.proxyuser.mcp-atlas.groups=analysts
```

`hosts` is matched against the address Atlas sees the request come from, and that is rarely the
pod's. On Kubernetes or OpenShift, a request that leaves the cluster usually carries the address
of the node the pod runs on (source NAT), or the cluster's egress address when an egress IP or an
egress gateway is set; a proxy or Knox in between shows its own address. Ask the network team
which address leaves the cluster, or read it in Atlas's access log after one request, and list
that address (all the nodes' addresses when there is no egress IP). A `doAs` refused only from
some pods is a node missing from `hosts`.

Narrow `hosts` to the addresses the server runs from, and `users` or `groups` to the users the
agents may act for. Atlas honours `doAs` only on a request authenticated with Kerberos, as its
code reads; verify on your target cluster that a request as the server's principal with
`doAs=<a user>` is served as that user (the audit of an entity, or Ranger's audit, names it),
and that a `doAs` outside the rule is refused.

**The server checks that `doAs` reaches Atlas before it serves.** Set
`ATLAS_IMPERSONATION_CHECK_USER` to a user the proxy-user rule allows, other than the principal
(an account kept for this check, with no rights in Ranger, is the safest). At start, and in
`--check --strict`, the server asks `GET /api/atlas/admin/session` with `doAs=<that user>` and
reads the `userName` Atlas answers:

- that user: the server starts;
- the server's own account, or any other user: it refuses to start, and says which;
- a `403`: it refuses to start, and points at the proxy-user rule (`hosts` must hold the address
  Atlas sees the requests come from: the node's or the egress address, not the pod's);
- the KDC refuses the server's own account (a keytab without the principal's current keys, a
  wrong principal, clocks apart): Atlas is not asked; it refuses to start, and points at
  `ATLAS_PRINCIPAL`, `ATLAS_KEYTAB` and the clocks;
- no answer (Atlas restarting, or down): it starts, but not ready. `/ready` answers
  `atlas_unreachable` while Atlas answers nothing at all, then `atlas_doas_unchecked` while Atlas
  answers but has not served the check, and asks again at each probe; a call that acts as its
  caller is refused, unsent, and asks again too. Once Atlas has served the check, the server serves; if Atlas then
  refuses it, `/ready` stays at `atlas_doas_refused` and the log says why.

This matters behind Knox. A Knox topology authenticates the server, then sends its own request
to Atlas, with its own `doAs` or none: Atlas then serves every request as Knox's user or as the
server's account, never as the caller, and Ranger grants each caller what that account may
read. A `doAs` the server sends to Knox does not reach Atlas: Knox puts its own, the user it
authenticated (the run in [`integration/knox/`](../../integration/knox/) checks it). Point
`ATLAS_URL` at Atlas itself in this mode, or use the `jwt` mode through Knox.

The negotiation is SPNEGO, with `pyspnego` (the `kerberos` extra, in the container image). Each
negotiation reads the keytab into a cache of its own in memory and asks the KDC for a ticket.
The token goes with the first request, without waiting for Atlas's challenge, so each request is
sent once; a `401` to a token is a refusal. The
negotiations run in threads, at most `ATLAS_MAX_CONCURRENT_REQUESTS` at once. A KDC that does not
answer is told apart from a refusal. Over plain `http` to another host this mode refuses to
start: anyone on the path could change the `doAs` of a request the server authenticated.

Keep the keytab as you would any service credential: whoever holds it can act as any user the
proxy-user rule allows.

## One identity for every caller (`service`, only when named)

```bash
export ATLAS_IDENTITY_MODE=service
export ATLAS_USER=mcp-reader
read -rs ATLAS_PASSWORD && export ATLAS_PASSWORD   # or ATLAS_PASSWORD_FILE, ATLAS_KNOX_TOKEN, or ATLAS_AUTH=kerberos
```

`read -rs` reads the password without showing it, so it stays out of your shell history. Every
request runs as that account, whoever calls: Atlas, Ranger and Atlas's own entity audit cannot
tell callers apart, and every caller reads what the account may read. The caller is still named
in this server's audit line (`subject`), next to the account Atlas saw (`atlas_user`). Give the
account read-only rights, and only on what every caller of this server may read. The server logs
a warning at start, and `--check` prints it:

```text
ATLAS_IDENTITY_MODE=service: every request reads Atlas as the account 'mcp-reader', whoever calls; Atlas and Ranger cannot tell callers apart
```

Every host receives it too, in the `instructions` of the MCP initialization, without the
account's name. A host, and the model it feeds, need to know that one account reads for every
caller, not which one:

```text
ATLAS_IDENTITY_MODE=service: every request reads Atlas as one service account, whoever calls; Atlas and Ranger cannot tell callers apart
```

In this mode, leave out `search_dsl` and `get_entity_audit` unless every caller needs them:

```bash
export MCP_EXCLUDE_TOOLS=search_dsl,get_entity_audit
```

- **`search_dsl`.** A broad DSL query can keep Atlas's graph busy, and in this mode Atlas and
  Ranger see only the account. A costly query, or a burst of them, cannot be tied to a caller on
  Atlas's side, nor limited there for one caller.
- **`get_entity_audit`.** The audit of an entity names the people who changed it, and when.
  In this mode every caller reads it for every entity the account may read, whatever Ranger
  grants the caller.

`search_entities` answers the same needs as `search_dsl` for an agent: a name, a type, a
classification or a term.

A password or a Knox token is refused over plain `http` to another host, and over plain
`http` to any host when `ATLAS_PROXY` carries it; Kerberos over `http` starts with a warning. Token verification stays on by default. To run without it, locally, also
set `MCP_AUTH_ENABLED=false` and `MCP_AUTH_REQUIRED=false`; the warnings then say so.

## Token verification

The host sends the user's access token from the identity provider, issued for this server. The
server verifies it and names the caller in the audit line. A host that supports MCP
authorization finds the identity provider through the protected resource metadata that the
server publishes when `MCP_RESOURCE_URL` is set.

The server refuses to start:

- if authentication is enabled without `MCP_JWKS_URL`, without `MCP_OIDC_ISSUER`, or without an
  audience of its own (`MCP_OIDC_AUDIENCE` or `MCP_RESOURCE_URL`): an authentication layer that
  cannot verify anything must not pretend to;
- when it must require a token it cannot verify (`MCP_AUTH_REQUIRED=true` with
  `MCP_AUTH_ENABLED=false`);
- in `jwt` or `impersonation` mode with `MCP_AUTH_ENABLED=false`;
- when an audience it accepts is also `ATLAS_TOKEN_EXCHANGE_AUDIENCE`.

The settings are in [Configuration](configuration.md#identity), and the refusals a caller gets in
[Operations](operations.md#refusals).

## What happens on a request

```mermaid
sequenceDiagram
    participant H as MCP host
    participant G as Middleware (ASGI)
    participant T as Tool
    participant I as Identity provider
    participant A as Atlas (via Knox)

    H->>G: POST /mcp  Authorization, X-Request-Id
    G->>G: request id: the trusted proxy's, or generated
    G->>G: verify JWT (JWKS, iss, aud = this server, exp) → Principal(subject)
    alt no valid token (none, forged, expired, issued for Atlas)
        G-->>H: 401  X-Reason: unauthenticated, what to send
    end
    G->>T: Principal in a ContextVar
    T->>T: gate: rate limits, a slot, the call's budget
    T->>T: validate arguments (GUID, type name, lengths, bounds)
    opt jwt mode, no valid exchanged token in memory
        T->>I: exchange the caller's token (RFC 8693)
        I-->>T: token whose audience is Knox
    end
    T->>A: GET /api/atlas/v2/...  X-Request-Id (jwt: Bearer; impersonation: SPNEGO + doAs; service: the account)
    A-->>T: JSON, as Ranger lets this user read it
    T->>T: shape, clean text, bound to MCP_MAX_RESULT_BYTES
    T->>G: audit line {request_id, tool, subject, atlas_user, entities, ok, ...}
    G-->>H: result  X-Request-Id
```
