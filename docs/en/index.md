<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="../images/logo-dark.svg">
    <img src="../images/logo-light.svg" width="240" alt="akko-mcp-atlas">
  </picture>
</p>

# akko-mcp-atlas documentation

**English** · [Français](../fr/index.md)

akko-mcp-atlas is an MCP server for the Apache Atlas data catalogue. Through it,
an agent searches the catalogue, reads entities, classifications, glossary terms, types and
lineage, with the rights of the user it acts for, and changes nothing. Start with the
[quickstart](quickstart.md), then open the page you need.

These pages describe `main`. The documentation of a release is at its tag.

## Learn

| Page | What it covers |
|---|---|
| [Quickstart](quickstart.md) | a local Atlas, the server, a host, a first question |
| [Compatibility](compatibility.md) | the Atlas, Knox and Python versions, the addresses, what each mode needs |

## Do

| Page | What it covers |
|---|---|
| [Deployment](deployment.md) | install and run, the transports, next to akko-mcp-trino, the container, Kubernetes and OpenShift |
| [Identity](identity.md) | the three identity modes, Knox and token exchange, Kerberos and `doAs`, the user claim, token verification |
| [Developers](developers.md) | the architecture, development, tool plugins, extensions |

## Look up

| Page | What it covers |
|---|---|
| [The tools](tools.md) | the nineteen tools, their arguments, their answers, their bounds, their errors |
| [Configuration](configuration.md) | every `ATLAS_*` and `MCP_*` variable, with its default and its limits |
| [Security](security.md) | what read-only covers, Atlas and Ranger first, untrusted catalogue text, the requests sent to Atlas |
| [Audit](audit.md) | every field of the audit line, the refusals, the start and stop, joining a call to Atlas and Ranger |
| [Operations](operations.md) | refusals, warnings, `--check`, logs, OpenTelemetry, health, metrics, several instances |

## Understand

| Page | What it covers |
|---|---|
| [Design](design.md) | the design document: what is reused, the architecture of 0.1.0, the second phase (writing); the original is in French, [`conception.md`](../fr/conception.md) |

## Reference files

These files stay at the root of the repository: [`CHANGELOG.md`](../../CHANGELOG.md),
[`SECURITY.md`](../../SECURITY.md), [`CONTRIBUTING.md`](../../CONTRIBUTING.md), and the
[audit schema](../audit-schema-v2.json). The Helm chart is in
[`charts/akko-mcp-atlas`](../../charts/akko-mcp-atlas/), the integration setup (Keycloak and
Atlas) in [`integration/`](../../integration/).
