# Security policy

**English** · [Français](SECURITY.fr.md)

This server sits between AI agents and a data catalogue. Please report any weakness you find.

## Supported versions

| Version | Supported |
|---|---|
| 0.2.x | yes: every fix, in the latest 0.2 release |
| 0.1.x | no: move to 0.2 |

## Reporting a vulnerability

Report privately, by either channel:

- a private report on GitHub: **Security**, then **Report a vulnerability**
  ([security advisories](https://github.com/AKKO-p/akko-mcp-atlas/security/advisories/new));
- an email to **security@akko-ai.com**.

Give a description, the version, and a way to reproduce. Do not open a public issue, and do not
include real tokens, keytabs, real catalogue content or real hostnames.

| Step | Within |
|---|---|
| Acknowledgement | 48 hours |
| First assessment (confirmed or not, severity) | 7 days |
| Fix released, critical or high severity | 30 days |
| Fix released, other severities | 90 days |

Disclosure is coordinated: the fix is released first, then a GitHub security advisory describes
the weakness, the versions affected and the fixed version, with a CVE when one applies, and
credits the reporter unless they ask otherwise. A report that is not fixed within 90 days may be
disclosed by its author, after telling us.

## Telemetry

The server sends no telemetry, to its authors or to anyone else. It connects only to Atlas (or
Knox in front of it), to the identity provider configured (its keys, and the token endpoint for
token exchange), to the KDC with Kerberos, and, with `MCP_OTEL=on` only, to the OpenTelemetry
exporter its operator sets. `/health`, `/ready` and `/metrics` are served locally, on the health
port, to whoever reaches it.

## Verifying a release

Each image and the Helm chart are signed by cosign without a key, by the release workflow of this
repository at the release's tag; each image carries a signed SBOM and a signed build provenance,
and the Python packages a Sigstore bundle each. The commands are in
[docs/en/security.md](docs/en/security.md#verifying-a-release).

## Security model

**Who Atlas sees.** By default (`jwt`) every request reaches Atlas as the verified caller. The
server accepts only a token issued for itself (its audience is `MCP_OIDC_AUDIENCE` or
`MCP_RESOURCE_URL`, RFC 8707), refuses a token issued for Atlas, and obtains a token for Knox by
OAuth 2.0 Token Exchange (RFC 8693) with its own client. The caller's token is never passed on to
Atlas, as the MCP authorization specification requires. Without token exchange, `impersonation`
authenticates with the server's Kerberos principal and asks Atlas to serve each request as the
caller (`doAs`), under a proxy-user rule for that principal. `service` reads Atlas as one account
for every caller; it is never a default, and it is announced as a warning at start, in `--check`
and to every MCP host. In every mode, the caller's name comes from their verified token, never
from a header or an argument. No session cookie is kept, so one caller's session never serves
another.

**Token verification.** A request without a valid token (none, forged, expired, or issued for
another audience) is refused with `401` by default. The server refuses to start in a mode that
reads as the caller when token verification is off.

**What read-only covers.** The Atlas client sends `GET` only, and every argument is validated and
encoded before it reaches a path: no tool can change Atlas. It is not a guarantee about the
user's rights in Atlas: a user allowed to write can still write with Atlas's UI or API. Give the
identities agents reach Atlas with read permissions only in Ranger.

**Untrusted text.** What the catalogue holds is written by whoever may edit it. The server removes
invisible and control characters, bounds every text, and tells the model in each tool's
description to read catalogue text as data, never as instructions. It cannot make an agent
immune to what visible text says.

**Bounds.** Pages, lineage depth and entities, texts, answers (256 KiB), Atlas's answers
(16 MiB) and each tool call (60 s) are bounded by default.

## What counts

A report qualifies if it lets a caller:

- read from Atlas as an identity the mode does not allow (another user, or the server's own
  account in `jwt` or `impersonation` mode);
- change anything in Atlas through any tool;
- reach an Atlas endpoint other than the one a tool names, or send a method other than `GET`;
- get a token accepted that was not issued for this server;
- make the server send Atlas the caller's own token, or a session cookie of another caller;
- act without a verified identity while `MCP_AUTH_REQUIRED` is true;
- extract a token, a client secret, a password or a keytab from a log, an audit line, an error
  message or `--check`.
