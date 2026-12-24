![akko-mcp-atlas](https://raw.githubusercontent.com/AKKO-p/akko-mcp-atlas/main/docs/images/logo-icon.svg)

# akko-mcp-atlas

**Give your AI agents read-only access to your Apache Atlas catalogue, as each user, and nothing more.**

akko-mcp-atlas is an [MCP](https://modelcontextprotocol.io) server for Apache Atlas, under the
Apache 2.0 license. An agent can use it to search the catalogue, read an entity or a table (by
its Trino name too), follow lineage, and read glossaries, terms and type definitions. Every
request it sends to Atlas is a `GET`: no tool writes.

- **Per-user rights by default.** In `jwt` mode, the default, the server verifies the user's
  token (issued for this server), exchanges it at the identity provider for a token whose
  audience is Atlas (OAuth 2.0 Token Exchange, RFC 8693, read by Knox's JWT provider), and Atlas
  and Ranger answer as that user. The user's token is never passed on, and a request without a
  valid token gets `401`.
- **Without token exchange**, `impersonation` mode uses the server's own Kerberos account (a
  keytab) and `doAs=<user>`, which Atlas honours for that proxy user only.
- **Or one identity, only when named** (`service` mode: Basic, a Knox token or Kerberos),
  announced as a warning at start and to every host.
- **Bounded and audited.** Pages, lineage depth, answer size and a time budget per tool call,
  one audit line per call and per refusal, JSON lines on request, and no token, password or
  address ever written to the logs.
- **Nineteen tools** in seven groups (all but `get_relationship` exposed by default), for any MCP host and any model: `search_entities`,
  `search_dsl`, `get_catalog_overview`, `get_entity`, `get_entities`, `get_entity_by_name`, `list_catalog_tables`,
  `describe_catalog_table`, `describe_catalog_tables`, `get_entity_classifications`, `get_entity_audit`, `get_lineage`, `list_glossaries`,
  `get_glossary`, `get_term`, `list_types`, `get_type`, `get_relationship`, `get_server_info`.
  Every error carries a `kind` that says what to do about it.

Source, documentation and issues: **[github.com/AKKO-p/akko-mcp-atlas](https://github.com/AKKO-p/akko-mcp-atlas)**

## Tags

| Tag | Meaning |
|---|---|
| `X.Y.Z` (e.g. `0.2.0`) | one release |
| `X.Y` (e.g. `0.1`) | the latest release of that minor line |
| `latest` | the latest release |
| `X.Y.Z-ubi9`, `X.Y-ubi9`, `ubi9` | the same, on Red Hat Universal Base Image 9 |

Every tag without a suffix is built for `linux/amd64` and `linux/arm64`, on Debian, runs as a
non-root user (uid 10001), carries the MIT Kerberos libraries (`ATLAS_AUTH=kerberos`), a health
check, an SBOM and its signed build provenance. The same images are published as
`ghcr.io/akko-p/akko-mcp-atlas`.

The `-ubi9` tags are built from
[`Dockerfile.ubi9`](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/Dockerfile.ubi9), with no
network, for `linux/amd64` only. They run as uid 1001 or as any uid of group 0 (OpenShift's
`restricted-v2`), on a read-only root filesystem.

## Verify an image

Each image is signed by cosign without a key, by the release workflow of the repository at the
release's tag, and carries a signed SBOM. Pin the image by digest, then check it:

```bash
VERSION=X.Y.Z
IDENTITY=https://github.com/AKKO-p/akko-mcp-atlas/.github/workflows/release.yml@refs/tags/v$VERSION
ISSUER=https://token.actions.githubusercontent.com
cosign verify --certificate-identity "$IDENTITY" --certificate-oidc-issuer "$ISSUER" \
  docker.io/akkoai/akko-mcp-atlas@sha256:...
cosign verify-attestation --type spdxjson --certificate-identity "$IDENTITY" \
  --certificate-oidc-issuer "$ISSUER" docker.io/akkoai/akko-mcp-atlas@sha256:... > /dev/null
```

The signed build provenance is on `ghcr.io/akko-p/akko-mcp-atlas`, under the same digest
(`cosign verify-attestation --type slsaprovenance1`).

## Run it

Each user with their own rights (`jwt`, the default), Atlas behind Knox trusting the same
identity provider. The client secret is read from a file, never from the command line:

```bash
docker run -d --name akko-mcp-atlas -p 3000:3000 -p 3001:3001 \
  -v "$PWD/client-secret:/run/secrets/client-secret:ro" \
  -e ATLAS_URL=https://knox.example.internal:8443/gateway/default/atlas \
  -e MCP_JWKS_URL=https://idp.example.com/realms/data/protocol/openid-connect/certs \
  -e MCP_OIDC_ISSUER=https://idp.example.com/realms/data \
  -e MCP_OIDC_AUDIENCE=akko-mcp-atlas -e MCP_JWT_USER_CLAIM=preferred_username \
  -e ATLAS_TOKEN_EXCHANGE_URL=https://idp.example.com/realms/data/protocol/openid-connect/token \
  -e ATLAS_TOKEN_EXCHANGE_CLIENT_ID=akko-mcp-atlas \
  -e ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET_FILE=/run/secrets/client-secret \
  -e ATLAS_TOKEN_EXCHANGE_AUDIENCE=atlas \
  -e 'ATLAS_CLUSTERS={"lakehouse": "primary"}' \
  akkoai/akko-mcp-atlas:0.1
```

Without token exchange, use `-e ATLAS_IDENTITY_MODE=impersonation -e ATLAS_AUTH=kerberos
-e ATLAS_PRINCIPAL=mcp-atlas@EXAMPLE.ORG -e ATLAS_KEYTAB=/run/secrets/mcp-atlas.keytab`, with the
keytab and the realm's `krb5.conf` (`KRB5_CONFIG`) mounted read-only. For one identity for every
caller, use `-e ATLAS_IDENTITY_MODE=service` with `ATLAS_USER` and `ATLAS_PASSWORD_FILE`, or
`ATLAS_KNOX_TOKEN_FILE`. A password, a Knox token or a caller's identity never travels over
`http`, except to `localhost` (a sidecar).

The MCP endpoint is `http://localhost:3000/mcp` (streamable HTTP); the host sends the user's
access token as `Authorization: Bearer <token>`. Then:

```bash
curl -s localhost:3001/health   # {"status":"ok"}
curl -s localhost:3001/ready    # ready once an address of ATLAS_URL is the active Atlas
docker run --rm akkoai/akko-mcp-atlas:0.1 akko-mcp-atlas --version
```

Before serving, `akko-mcp-atlas --check` prints the effective configuration (never a secret, never
an address) and exits with status 2 if a setting would stop the server from starting;
`--check --strict` also asks Atlas whether it is ready.

On Kubernetes and OpenShift, use the Helm chart (`charts/akko-mcp-atlas` in the repository, and
`oci://ghcr.io/akko-p/charts/akko-mcp-atlas` for each release).

## About

Built and maintained by [AKKO](https://akko-ai.com), a French project working on governed access
for AI agents to enterprise data. Security reports: security@akko-ai.com.
