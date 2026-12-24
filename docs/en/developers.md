# Developers

**English** · [Français](../fr/developers.md)

## Contributing to the docs

The documentation exists in English (`docs/en`) and in French (`docs/fr`), page for page, with
the same headings in the same order and the same commands; the READMEs, `SECURITY` and
`CONTRIBUTING` too. Update both languages in the same pull request. The design document is
written in French ([`conception.md`](../fr/conception.md)) and translated in
[`design.md`](design.md). The pages use these terms:

| Term | Meaning |
|---|---|
| caller | the user an agent acts for, as their verified token names them |
| host | the MCP client application (Claude Desktop, Cursor, VS Code, an agent) |
| identity mode | how the server reaches Atlas for a caller: `jwt`, `impersonation`, `service` |
| catalogue | what Atlas holds: entities, classifications, glossaries, types, lineage |
| Trino name | `catalog.schema.table`, as akko-mcp-trino and Trino name a table |
| refusal | a request turned away before any tool ran, with an audit line of its own |

## Architecture

```mermaid
flowchart TB
    Client["MCP client<br/>streamable-http, sse or stdio"]
    MW["ASGI middleware<br/>request id, client address, JWT guard (JWKS), HTTP limits, refusals audited"]
    Gate["CallGate<br/>rate limits per caller and per client, slots (busy), budget, cancellation"]
    Tools["Tools (read only)<br/>argument checks, shaping, cleaning, bounds"]
    Identity["CallIdentity<br/>jwt: token exchange · impersonation: doAs · service: one account"]
    AtlasClient["AtlasClient<br/>GET only, HA addresses, bounded bodies, Atlas error codes"]
    Atlas["Apache Atlas<br/>(direct or through Knox)"]

    Client --> MW --> Gate --> Tools
    Tools --> Identity
    Tools --> AtlasClient --> Atlas
```

| Module | Role |
|---|---|
| `__main__` | the command line (`--check`, `--strict`, `--version`) and the assembly of the process |
| `app`, `middleware`, `http_limits`, `transport_security` | the served ASGI app, whatever the transport: the identity guard, refusals, request id, client address, header and body bounds, the Host filter |
| `auth`, `identity` | JWT verification by JWKS, fail-closed; the verified caller and their token, in context variables |
| `token_exchange`, `bounded_http` | RFC 8693 exchange, cached and shared, bounded in time and size |
| `execution`, `cancellation` | the `CallGate`: rate limits, slots, budget, cancellation when the client leaves |
| `tooling`, `tools`, `shaping`, `text` | the registrar and its annotations, the eighteen tools, the shaping of Atlas's documents, the cleaning of text |
| `atlas.settings`, `atlas.client`, `atlas.identity`, `atlas.spnego`, `atlas.secrets`, `atlas.errors` | the connection: settings checked once, the GET-only client, the credentials of a call, SPNEGO, secrets from files, the failures |
| `audit`, `lifecycle`, `log_writer`, `logs` | the audit line, `server_start` and `server_stop`, the writer thread, text or JSON logs |
| `metrics`, `health`, `spans`, `otel` | Prometheus, `/health` and `/ready`, OpenTelemetry spans |
| `shutdown` | a clean stop on SIGTERM |
| `plugins`, `extensions` | what another package adds, by entry point |

The rule that ties them: there is exactly one code path that builds the served app and mounts the
identity guard on it, whatever the transport, and exactly one client to Atlas, which sends `GET`
only.

## Development

```bash
git clone https://github.com/AKKO-p/akko-mcp-atlas.git
cd akko-mcp-atlas
python -m venv .venv && source .venv/bin/activate
pip install --require-hashes -r requirements/build.txt -r requirements/dev.txt
pip install --no-deps --no-build-isolation -e .
pytest
```

`pytest` runs every test with branch coverage and fails under 100 %. The tests use a double of
Atlas (`tests/atlas_double.py`) and a fake SPNEGO (`tests/atlas/fake_spnego.py`), so they need
neither an Atlas nor a KDC. [CONTRIBUTING.md](../../CONTRIBUTING.md) gives the other checks.

## Tool plugins

A tool plugin is a function another package registers under the entry point group
`akko_mcp_atlas.tools`, and that the operator names in `MCP_TOOL_PLUGINS`. Nothing is loaded that
is not named, and an unknown name refuses to start. The function receives the server (`mcp`) and
the Atlas client, and, when it takes a third argument, the built-in tools' object, whose
`identity` gives the credentials of the current call:

```python
import json

from akko_mcp_atlas.atlas.client import segment
from akko_mcp_atlas.audit import note
from akko_mcp_atlas.tools import check_guid


def register(mcp, client, tools):
    @mcp.tool(structured_output=False)
    async def count_columns(guid: str) -> str:
        """How many columns a table entity has."""
        check_guid(guid)
        credentials = await tools.identity.credentials()
        doc = await client.get(f"/v2/entity/guid/{segment(guid)}", credentials=credentials)
        columns = doc.get("entity", {}).get("relationshipAttributes", {}).get("columns") or []
        note(entities=[guid], rows=1)
        return json.dumps({"guid": guid, "columns": len(columns)})
```

```toml
[project.entry-points."akko_mcp_atlas.tools"]
count-columns = "my_package.plugin:register"
```

Every tool a plugin adds is audited like a built-in one, runs through the same gate and has the
same time budget. Three rules:

- **Always pass the call's credentials.** `client.get` requires `credentials`, a keyword
  argument: take them from `await tools.identity.credentials()`, which also notes `atlas_user`
  for the audit and refuses a call without a verified caller. `Credentials()` alone would send
  the server's own account (in `impersonation` mode, its Kerberos principal without `doAs`).
- **State what the tool does.** `registrar.tool(title)` registers a read-only tool; a tool that
  writes says so: `registrar.tool(title, read_only=False, destructive=..., idempotent=...)`,
  and hosts read these annotations to ask the user before a call.
- **Validate and encode.** Check arguments (`check_guid`, `check_type_name`, `check_text`) and
  put a value into a path with `segment`, never by concatenation.
- **Say what the call did.** `note(entities=..., rows=..., truncated=...)` fills the audit line;
  `note(query=text)` keeps its SHA-256.

The client sends `GET` only, whatever a plugin asks: a plugin cannot write through it. A plugin's
tools carry no annotation unless it passes them, and belong to no group of `MCP_TOOLSETS`:
`MCP_EXCLUDE_TOOLS` can still leave them out.

## Extensions

An extension adds to the server beyond tools. A package registers a factory
`(config, env) -> Extension` under the entry point group `akko_mcp_atlas.extensions`, and the
operator names it in `MCP_EXTENSIONS`. A factory that raises `ValueError` on a setting it cannot
serve refuses the start. `Extension` (in `akko_mcp_atlas.extensions`) is the base class; every
hook does nothing:

| Hook | What it adds |
|---|---|
| `check_lines()` | lines `--check` prints, never a secret |
| `audiences()` | token audiences accepted besides `MCP_OIDC_AUDIENCE` |
| `before_auth(admission)` | a refusal before the token is looked at |
| `after_auth(admission)` | a refusal once the core has verified the token (or found none) |
| `public_documents()` | JSON documents served without a token, by path |
| `challenge(refusal)` | the `WWW-Authenticate` of a refusal |
| `routes()` | Starlette routes, behind the identity guard |
| `wrap_audit(audit)` | the audit sink the server writes to, to add fields to the line |
| `tool_registrars()` | tool registrars, called like a tool plugin's |

An extension never widens what the core allows: a guard may only refuse (`Refusal(reason,
status, error, headers, message)`), it runs after the core has verified the token, never instead
of it, and the client sends `GET` only whatever it answers. A field it adds to the audit line
never takes the place of a field of the core. Atlas and Ranger still decide what the caller may
read.
