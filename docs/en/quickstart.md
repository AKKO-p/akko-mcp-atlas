# Quickstart

**English** · [Français](../fr/quickstart.md)

## Start an Atlas

This page runs the server against an Atlas on your machine, as one local account, to see the
tools at work. It is a trial: the `service` mode and plain `http` are accepted here only because
the account is a local one and the address is a loopback one. [Deployment](deployment.md) runs
the server with each user's own rights.

You need an Atlas 2.x that answers on `http://localhost:21000`, with its default `admin` account:
a container of Apache Atlas 2.1.0 or 2.3.0, such as those used to develop this server, or the
compose project in [`integration/`](../../integration/). Atlas takes a few minutes to start; it is
ready when this answers `ACTIVE`:

```bash
curl -s -u admin:admin http://localhost:21000/api/atlas/admin/status
```

## Install and check

```bash
pip install akko-mcp-atlas
export ATLAS_URL=http://localhost:21000
export ATLAS_IDENTITY_MODE=service
export ATLAS_USER=admin
export ATLAS_PASSWORD=admin
export MCP_AUTH_ENABLED=false
export MCP_AUTH_REQUIRED=false
akko-mcp-atlas --check --strict
```

`--check` prints the effective settings, never the password, then two warnings: every request
reads Atlas as `admin`, and no caller is verified. They are what this trial is. `--strict` adds
`atlas readiness: reachable` once Atlas answers as an active server.

## Connect a host

Over stdio, the host starts the server itself. For Claude Desktop, put this in
`claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "atlas": {
      "command": "uvx",
      "args": ["akko-mcp-atlas"],
      "env": {
        "MCP_TRANSPORT": "stdio",
        "ATLAS_URL": "http://localhost:21000",
        "ATLAS_IDENTITY_MODE": "service",
        "ATLAS_USER": "admin",
        "ATLAS_PASSWORD": "admin",
        "MCP_AUTH_ENABLED": "false",
        "MCP_AUTH_REQUIRED": "false"
      }
    }
  }
}
```

Over HTTP, start it with `akko-mcp-atlas` in the shell above, and point the host at
`http://localhost:3000/mcp`. Any MCP client works: the official Python SDK, Cursor, VS Code, or an
agent of your own on any model.

## Ask a question

Ask *"Which Hive tables do we have, and what is in the first one?"* The model calls
`search_entities` with `type_name` `hive_table`, then `get_entity` with a GUID it got, and the
server answers compact JSON:

```text
{"entities":[{"guid":"3f6c...","type":"hive_table","name":"payments","qualified_name":"finance.payments@primary","status":"ACTIVE","owner":"finance-data"}],"count":1}
```

Then ask *"Where does the data of that table come from?"*: `get_lineage` answers the tables and
processes upstream. A fresh Atlas holds no entity of its own: load the sample data of your Atlas
distribution, or point the server at a test cluster, to see more.

## Next

Read [Identity](identity.md) to choose how the server reaches Atlas for each user,
[Deployment](deployment.md) to run it against Knox with token exchange, and
[The tools](tools.md) for what each tool reads and answers.
