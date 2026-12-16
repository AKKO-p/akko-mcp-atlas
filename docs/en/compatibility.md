# Compatibility

**English** · [Français](../fr/compatibility.md)

## Supported versions

| | Supported |
|---|---|
| Python | 3.12, 3.13 (tested on both) |
| Apache Atlas | 2.1 to 2.4 |
| Apache Knox | optional; for the `jwt` mode, a topology that accepts a Bearer JWT |
| Apache Atlas API | REST v2 (`/api/atlas/v2/...`) and `admin/version`, `admin/status`; `GET` only |
| Identity providers | any OIDC provider that publishes a JWKS; OAuth 2.0 Token Exchange (RFC 8693) for the default `jwt` mode, such as Keycloak's standard token exchange |
| Kerberos | MIT Kerberos, through `pyspnego` (the `kerberos` extra), for `impersonation` and a Kerberos service account |
| MCP | transports `streamable-http`, `sse` and `stdio`, through the official `mcp` SDK 2.x |
| Models | any: the server never talks to a model |

During development, the server was run against containers of Apache Atlas 2.1.0 and 2.3.0. The
endpoints it reads all belong to the v2 REST API of the Atlas versions above.

## Addresses

`ATLAS_URL` is the base address; the server adds `/api/atlas/...`.

| Path to Atlas | `ATLAS_URL` | Notes |
|---|---|---|
| through Knox | `https://<knox>:8443/gateway/<topology>/atlas` | the Knox topology that exposes Atlas; the `jwt` mode needs it to accept a Bearer JWT from your identity provider |
| direct, TLS | `https://<host>:21443` | Atlas's default TLS port; use the one your Atlas listens on |
| direct, plain | `http://<host>:21000` | Atlas's default port; accepted for `service` without a password or token, for Kerberos with a warning, and for any mode on a loopback address |
| high availability | two addresses, comma-separated | the passive server's redirect to the active one is followed; a silent address is set aside |

## What each mode needs

| Mode | From Atlas and Knox | From the identity provider |
|---|---|---|
| `jwt` | Knox (or an Atlas) that verifies a Bearer JWT: its signature, its issuer, its audience, and the user claim it reads. Check the JWT provider of the topology on your Knox version | token exchange for this server's confidential client, with the audience Knox accepts |
| `impersonation` | Kerberos on Atlas, and `atlas.proxyuser.<principal>.hosts`, `.users`, `.groups` in `atlas-application.properties` for the server's principal. Atlas honours `doAs` only on a Kerberos request, as its code reads: verify it on the target cluster | tokens issued for this server, with a user claim that holds the login Atlas knows |
| `service` | one account with read rights in Ranger | tokens issued for this server, unless authentication is off |

## MCP hosts and models

The tools' schemas hold strings, integers, booleans and enumerations with defaults, without
`anyOf`: models that handle `anyOf` badly, Mistral's among them, call them as written. Each
answer is JSON sent once, as text, without a structured copy, so that the model reads it once.
Hosts that send `clientInfo` are named in the audit (`mcp_client`); hosts of the 2026-07-28
revision declare it in every request.

## What 0.1.0 does not do

- No write: classifying, assigning terms and editing descriptions are planned for a later
  release, off by default ([Design](design.md#4-second-phase-writing)). `MCP_READ_ONLY=false` is
  refused.
- No Atlas v1 API, no bulk endpoint, no export or import.
- No session with Atlas: every request authenticates on its own.
