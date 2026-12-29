# Deployment

**English** · [Français](../fr/deployment.md)

## Install

```bash
pip install akko-mcp-atlas                 # or: pipx install akko-mcp-atlas
pip install 'akko-mcp-atlas[kerberos]'     # ATLAS_AUTH=kerberos: impersonation, or a Kerberos service account
uvx akko-mcp-atlas --version               # run it without installing, the way most MCP hosts do
```

The `kerberos` extra builds `pyspnego` with its Kerberos bindings, which need the MIT Kerberos
headers (`libkrb5-dev` on Debian, `krb5-devel` on Red Hat). The `otel` extra adds the
OpenTelemetry SDK for `MCP_OTEL=on`. You can also install from source:

```bash
git clone https://github.com/AKKO-p/akko-mcp-atlas.git
cd akko-mcp-atlas
python -m venv .venv && source .venv/bin/activate
pip install -e .
```

The package installs a Python module (`akko_mcp_atlas`) and a command (`akko-mcp-atlas`).
`python -m akko_mcp_atlas` runs the same entrypoint. Python 3.12 or 3.13 is required.

## Run

Point the server at Atlas and at your identity provider, then start it. The defaults are the
safe ones: each request runs as the caller (`jwt`), and the server refuses a request without a
valid token.

```bash
export ATLAS_URL=https://knox.example.com:8443/gateway/default/atlas
export ATLAS_CLUSTERS='{"hive": "primary", "iceberg": "primary"}'   # optional: Trino catalogs to Atlas clusters

# Token verification: tokens issued for this server, checked against the IdP's JWKS
export MCP_JWKS_URL=https://idp.example.com/realms/data/protocol/openid-connect/certs
export MCP_OIDC_ISSUER=https://idp.example.com/realms/data
export MCP_OIDC_AUDIENCE=akko-mcp-atlas      # the audience the IdP gives tokens for this server
export MCP_RESOURCE_URL=https://mcp-atlas.example.com/mcp   # optional: this server's canonical URL
export MCP_JWT_USER_CLAIM=preferred_username # Keycloak; the default is sub

# A token for Knox, by token exchange (RFC 8693), never the caller's own
export ATLAS_TOKEN_EXCHANGE_URL=https://idp.example.com/realms/data/protocol/openid-connect/token
export ATLAS_TOKEN_EXCHANGE_CLIENT_ID=akko-mcp-atlas
read -rs ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET && export ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET
export ATLAS_TOKEN_EXCHANGE_AUDIENCE=knox

akko-mcp-atlas --check
akko-mcp-atlas
```

`read -rs` reads the client secret without showing it, so it stays out of your shell history.
[Identity](identity.md) covers the other identity modes. `--check` prints the effective
configuration (never a secret) and any warning, and exits with status 2 if a setting would stop
the server from starting; `--check --strict` also asks Atlas whether it is ready. Once started,
the server logs:

```text
INFO:akko_mcp_atlas.__main__:serving transport=streamable-http port=3000 auth=True strict=True identity=jwt extensions=none
```

Check that it is alive and can reach Atlas:

```bash
curl -s localhost:3001/health   # {"status":"ok"}       never touches Atlas
curl -s localhost:3001/ready    # {"status":"ready"}    GET /api/atlas/admin/status, then admin/version
curl -s localhost:3001/metrics  # Prometheus exposition
```

When Atlas does not answer, `/ready` returns `503` with `{"status": "error", "reason": ...}`, a
short code such as `atlas_unreachable` or `atlas_tls_failed`, never the error itself, which goes
to the server's log ([Health and metrics](operations.md#health-and-metrics) lists the codes).

## Transports

`streamable-http` (`/mcp`) is the default, and what current hosts expect. Set
`MCP_TRANSPORT=sse` for older hosts (`/sse`); token verification is the same on both. With
`MCP_TRANSPORT=stdio`, the host starts the server itself, as one user: the token is
`MCP_USER_TOKEN`, verified at start like a bearer header, and, in `jwt` mode, exchanged for Atlas.
A missing or invalid token refuses to start when `MCP_AUTH_REQUIRED=true`. An entry for a host
such as Claude Desktop:

```json
{
  "mcpServers": {
    "atlas": {
      "command": "uvx",
      "args": ["akko-mcp-atlas"],
      "env": {
        "MCP_TRANSPORT": "stdio",
        "ATLAS_URL": "https://knox.example.com:8443/gateway/default/atlas",
        "MCP_JWKS_URL": "https://idp.example.com/realms/data/protocol/openid-connect/certs",
        "MCP_OIDC_ISSUER": "https://idp.example.com/realms/data",
        "MCP_OIDC_AUDIENCE": "akko-mcp-atlas",
        "MCP_JWT_USER_CLAIM": "preferred_username",
        "MCP_USER_TOKEN": "<the user's access token>",
        "ATLAS_TOKEN_EXCHANGE_URL": "https://idp.example.com/realms/data/protocol/openid-connect/token",
        "ATLAS_TOKEN_EXCHANGE_CLIENT_ID": "akko-mcp-atlas",
        "ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET": "<the client secret>",
        "ATLAS_TOKEN_EXCHANGE_AUDIENCE": "knox"
      }
    }
  }
}
```

Over HTTP, a host reaches `http://<server>:3000/mcp` and sends the user's access token as
`Authorization: Bearer <token>`.

## Next to akko-mcp-trino

[akko-mcp-trino](https://github.com/AKKO-p/akko-mcp-trino) reads the data; this server reads what
the catalogue says about it. Both take the same Trino names: give this server the mapping from
Trino catalogs to Atlas clusters, and `describe_catalog_table` reads `hive.finance.payments` as
`finance.payments@primary`, while every table entity it answers carries its `trino_names`:

```bash
export ATLAS_CLUSTERS='{"hive": "primary", "iceberg": "primary"}'
export ATLAS_TABLE_TYPES=hive_table,iceberg_table
```

Connect an agent to both servers. With the same identity provider and the same user claim, the
same user is seen by Trino and by Atlas, and Ranger applies its policies to both. akko-mcp-trino
also has its own Atlas context provider, which adds descriptions to its own answers; this server
gives the agent the whole catalogue instead: search, lineage, glossary, types.

## Container

The repository ships two Dockerfiles: [`Dockerfile`](../../Dockerfile), on Debian slim, which runs
as the non-root user `mcp` (uid 10001), and [`Dockerfile.ubi9`](../../Dockerfile.ubi9), on Red Hat
UBI 9. Both carry the `kerberos` extra and the MIT Kerberos libraries, a health check on
`/health` and OCI labels, and install every dependency from the lock `requirements/image.txt`, at
exact versions and with their hashes (see [CONTRIBUTING.md](../../CONTRIBUTING.md)). The images
published by each release are signed ([Security](security.md#verifying-a-release)).

```bash
docker build -t akko-mcp-atlas:0.2.0 .
read -rs ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET && export ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET
docker run -d --name akko-mcp-atlas -p 3000:3000 -p 3001:3001 \
  -e ATLAS_URL=https://knox.example.com:8443/gateway/default/atlas \
  -e MCP_JWKS_URL=https://idp.example.com/realms/data/protocol/openid-connect/certs \
  -e MCP_OIDC_ISSUER=https://idp.example.com/realms/data \
  -e MCP_OIDC_AUDIENCE=akko-mcp-atlas -e MCP_JWT_USER_CLAIM=preferred_username \
  -e ATLAS_TOKEN_EXCHANGE_URL=https://idp.example.com/realms/data/protocol/openid-connect/token \
  -e ATLAS_TOKEN_EXCHANGE_CLIENT_ID=akko-mcp-atlas -e ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET \
  -e ATLAS_TOKEN_EXCHANGE_AUDIENCE=knox \
  akko-mcp-atlas:0.2.0
```

An `-e` without a value passes the variable of your shell, so no secret is typed on the command
line. For `impersonation`, mount the keytab read-only and name it:

```bash
docker run -d --name akko-mcp-atlas -p 3000:3000 -p 3001:3001 \
  -v /etc/security/keytabs/mcp-atlas.keytab:/keytabs/mcp-atlas.keytab:ro \
  -v /etc/krb5.conf:/etc/krb5.conf:ro \
  -e ATLAS_IDENTITY_MODE=impersonation -e ATLAS_AUTH=kerberos \
  -e ATLAS_PRINCIPAL=mcp-atlas/mcp.example.com@EXAMPLE.COM \
  -e ATLAS_KEYTAB=/keytabs/mcp-atlas.keytab \
  -e ATLAS_URL=https://atlas.example.com:21443 \
  -e MCP_JWKS_URL=https://idp.example.com/realms/data/protocol/openid-connect/certs \
  -e MCP_OIDC_ISSUER=https://idp.example.com/realms/data \
  -e MCP_OIDC_AUDIENCE=akko-mcp-atlas -e MCP_JWT_USER_CLAIM=preferred_username \
  akko-mcp-atlas:0.2.0
```

`--check` works in a container too:

```bash
docker run --rm -e ATLAS_URL=... -e MCP_JWKS_URL=... akko-mcp-atlas:0.2.0 akko-mcp-atlas --check
```

The image's root filesystem may be read-only: the server writes nothing to disk.

## Kubernetes and OpenShift

The Helm chart is in [`charts/akko-mcp-atlas`](../../charts/akko-mcp-atlas/); its README lists its
values. Whatever the platform:

- point the liveness probe at `/health` and the readiness probe at `/ready`, on the health port;
  keep `MCP_READY_TIMEOUT_SECONDS` under the probe's timeout;
- keep secrets (the token exchange's client secret, a password, a Knox token, a keytab) in
  Kubernetes secrets, mounted as files: `ATLAS_PASSWORD_FILE` and `ATLAS_KNOX_TOKEN_FILE` are read
  again when the secret is rotated;
- set `MCP_TRUSTED_PROXIES` to the ingress controller's or the router's addresses, so that the
  audit names the client;
- set `terminationGracePeriodSeconds` above `MCP_SHUTDOWN_DELAY_SECONDS` plus
  `MCP_SHUTDOWN_TIMEOUT_SECONDS` ([Operations](operations.md#several-instances-and-a-clean-stop));
- let only the ingress reach the MCP port, and only Prometheus and the kubelet reach the health
  port;
- on OpenShift, the UBI 9 image runs under an arbitrary uid of group 0; the Debian image's user
  is numeric (10001), so `runAsNonRoot` holds without a `runAsUser`.

### Memory

A pod needs about 150 MiB, plus, at the peak, `ATLAS_MAX_CONCURRENT_REQUESTS` answers of
`ATLAS_MAX_RESPONSE_BYTES` held at once, each about 6 times its size once parsed as JSON:

    memory ≈ 150 MiB + ATLAS_MAX_CONCURRENT_REQUESTS × ATLAS_MAX_RESPONSE_BYTES × 6
           ≈ 150 MiB + 16 × 4 MiB × 6 ≈ 550 MiB with the defaults

The chart's default limit is 1Gi (request 256Mi); its production values request 576Mi, so that a
node never runs short at the peak, and run two to six replicas behind a disruption budget. Raise
the limit with either setting. With `networkPolicy.enabled`, the egress to Atlas takes its ports
from `atlas.urls` (443 or 80 when an address names none); see the chart's README.

## First release

What a first release needs once, outside the repository:

- **GHCR packages are private when first pushed.** After the first release, open the
  repository owner's packages and make the image (`akko-mcp-atlas`) and the chart
  (`charts/akko-mcp-atlas`) public, or nobody can pull them without a token.
- **Docker Hub.** The chart's default image is `akkoai/akko-mcp-atlas` on Docker Hub. The release
  pushes it there only when the repository variable `DOCKERHUB_USERNAME` and the secret
  `DOCKERHUB_TOKEN` are set; without them the image goes to GHCR only, and the chart's default
  image does not exist (set `image.repository` to the GHCR image then).
- **PyPI.** Add a trusted publisher for the project on pypi.org (this repository,
  `release.yml`, environment `pypi`) and set the repository variable
  `PYPI_TRUSTED_PUBLISHING=true`; until then the release uploads nothing to PyPI. The `registry`
  workflow, which lists the release in the MCP registry, needs the version on PyPI first.
- **OpenSSF Scorecard.** Its results are published only for a public repository; on a private
  one the Scorecard workflow fails at the publish step.

## Trying it locally

The [`integration/`](../../integration/) folder starts Keycloak and an Atlas together with Docker
Compose; the [quickstart](quickstart.md) goes from there to a first question. To read a local
Atlas without an identity provider, the `service` mode with a Basic account over loopback `http`
is enough, for a trial only:

```bash
export ATLAS_URL=http://localhost:21000
export ATLAS_IDENTITY_MODE=service
export ATLAS_USER=admin
export ATLAS_PASSWORD=admin
export MCP_AUTH_ENABLED=false
export MCP_AUTH_REQUIRED=false
akko-mcp-atlas --check
```
