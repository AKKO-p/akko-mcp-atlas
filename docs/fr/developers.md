# Développeurs

[English](../en/developers.md) · **Français**

## Contribuer à la documentation

La documentation existe en anglais (`docs/en`) et en français (`docs/fr`), page pour page, avec
les mêmes titres dans le même ordre et les mêmes commandes ; les README, `SECURITY` et
`CONTRIBUTING` aussi. Mettez à jour les deux langues dans la même pull request. Le document de
conception est écrit en français ([`conception.md`](conception.md)) et traduit dans
[`design.md`](../en/design.md). Les pages emploient ces termes :

| Terme | Sens |
|---|---|
| appelant | l'utilisateur pour qui agit un agent, tel que le nomme son jeton vérifié |
| hôte | l'application cliente MCP (Claude Desktop, Cursor, VS Code, un agent) |
| mode d'identité | comment le serveur joint Atlas pour un appelant : `jwt`, `impersonation`, `service` |
| catalogue | ce que contient Atlas : entités, classifications, glossaires, types, lignage |
| nom Trino | `catalogue.schéma.table`, comme akko-mcp-trino et Trino nomment une table |
| refus | une requête écartée avant qu'un outil s'exécute, avec une ligne d'audit à elle |

## Architecture

```mermaid
flowchart TB
    Client["Client MCP<br/>streamable-http, sse ou stdio"]
    MW["Middleware ASGI<br/>id de requête, adresse du client, garde JWT (JWKS), limites HTTP, refus audités"]
    Gate["CallGate<br/>limites de débit par appelant et par client, places (busy), budget, annulation"]
    Tools["Outils (lecture seule)<br/>vérification des arguments, mise en forme, nettoyage, bornes"]
    Identity["CallIdentity<br/>jwt : échange de jetons · impersonation : doAs · service : un compte"]
    AtlasClient["AtlasClient<br/>GET seulement, adresses HA, corps bornés, codes d'erreur d'Atlas"]
    Atlas["Apache Atlas<br/>(direct ou via Knox)"]

    Client --> MW --> Gate --> Tools
    Tools --> Identity
    Tools --> AtlasClient --> Atlas
```

| Module | Rôle |
|---|---|
| `__main__` | la ligne de commande (`--check`, `--strict`, `--version`) et l'assemblage du processus |
| `app`, `middleware`, `http_limits`, `transport_security` | l'app ASGI servie, quel que soit le transport : la garde d'identité, les refus, l'id de requête, l'adresse du client, les bornes des en-têtes et des corps, le filtre Host |
| `auth`, `identity` | la vérification JWT par JWKS, fermée en cas de doute ; l'appelant vérifié et son jeton, dans des variables de contexte |
| `token_exchange`, `bounded_http` | l'échange RFC 8693, gardé en mémoire et partagé, borné en temps et en taille |
| `execution`, `cancellation` | la `CallGate` : limites de débit, places, budget, annulation quand le client part |
| `tooling`, `tools`, `shaping`, `text` | l'enregistreur et ses annotations, les dix-neuf outils, la mise en forme des documents d'Atlas, le nettoyage du texte |
| `atlas.settings`, `atlas.client`, `atlas.identity`, `atlas.spnego`, `atlas.secrets`, `atlas.errors` | la connexion : réglages vérifiés une fois, le client GET seulement, les identifiants d'un appel, SPNEGO, les secrets en fichiers, les échecs |
| `audit`, `lifecycle`, `log_writer`, `logs` | la ligne d'audit, `server_start` et `server_stop`, le thread d'écriture, les journaux texte ou JSON |
| `metrics`, `health`, `spans`, `otel` | Prometheus, `/health` et `/ready`, les spans OpenTelemetry |
| `shutdown` | un arrêt propre sur SIGTERM |
| `plugins`, `extensions` | ce qu'ajoute un autre paquet, par point d'entrée |

La règle qui les lie : il y a exactement un chemin de code qui construit l'app servie et y monte
la garde d'identité, quel que soit le transport, et exactement un client d'Atlas, qui n'envoie que
des `GET`.

## Développement

```bash
git clone https://github.com/AKKO-p/akko-mcp-atlas.git
cd akko-mcp-atlas
python -m venv .venv && source .venv/bin/activate
pip install --require-hashes -r requirements/build.txt -r requirements/dev.txt
pip install --no-deps --no-build-isolation -e .
pytest
```

`pytest` lance chaque test avec la couverture des branches et échoue sous 100 %. Les tests
utilisent une doublure d'Atlas (`tests/atlas_double.py`) et un faux SPNEGO
(`tests/atlas/fake_spnego.py`) : ils n'ont besoin ni d'un Atlas ni d'un KDC.
[CONTRIBUTING.fr.md](../../CONTRIBUTING.fr.md) donne les autres vérifications.

## Plugins d'outils

Un plugin d'outils est une fonction qu'un autre paquet enregistre sous le groupe de points
d'entrée `akko_mcp_atlas.tools`, et que l'opérateur nomme dans `MCP_TOOL_PLUGINS`. Rien n'est
chargé sans être nommé, et un nom inconnu empêche le démarrage. La fonction reçoit le serveur
(`mcp`) et le client Atlas, et, quand elle prend un troisième argument, l'objet des outils
intégrés, dont `identity` donne les identifiants de l'appel en cours :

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

Chaque outil qu'ajoute un plugin est audité comme un outil intégré, passe par la même porte et a
le même budget de temps. Trois règles :

- **Passez toujours les identifiants de l'appel.** `client.get` exige `credentials`, un argument
  nommé : prenez-les de `await tools.identity.credentials()`, qui note aussi `atlas_user` pour
  l'audit et refuse un appel sans appelant vérifié. `Credentials()` seul enverrait le compte
  propre du serveur (en mode `impersonation`, son principal Kerberos sans `doAs`).
- **Dites ce que fait l'outil.** `registrar.tool(titre)` enregistre un outil en lecture seule ;
  un outil qui écrit le dit : `registrar.tool(titre, read_only=False, destructive=...,
  idempotent=...)`, et les hôtes lisent ces annotations pour demander à l'utilisateur avant un
  appel.
- **Validez et encodez.** Vérifiez les arguments (`check_guid`, `check_type_name`, `check_text`)
  et placez une valeur dans un chemin avec `segment`, jamais par concaténation.
- **Dites ce qu'a fait l'appel.** `note(entities=..., rows=..., truncated=...)` remplit la ligne
  d'audit ; `note(query=texte)` en garde le SHA-256.

Le client n'envoie que des `GET`, quoi que demande un plugin : un plugin ne peut pas écrire par
lui. Les outils d'un plugin ne portent aucune annotation s'il ne les passe pas, et
n'appartiennent à aucun groupe de `MCP_TOOLSETS` : `MCP_EXCLUDE_TOOLS` peut toujours les retirer.

## Extensions

Une extension ajoute au serveur au-delà des outils. Un paquet enregistre une fabrique
`(config, env) -> Extension` sous le groupe de points d'entrée `akko_mcp_atlas.extensions`, et
l'opérateur la nomme dans `MCP_EXTENSIONS`. Une fabrique qui lève `ValueError` sur un réglage
qu'elle ne peut pas servir empêche le démarrage. `Extension` (dans `akko_mcp_atlas.extensions`)
est la classe de base ; chaque point d'accroche ne fait rien :

| Point d'accroche | Ce qu'il ajoute |
|---|---|
| `check_lines()` | des lignes qu'affiche `--check`, jamais un secret |
| `audiences()` | des audiences de jeton acceptées en plus de `MCP_OIDC_AUDIENCE` |
| `before_auth(admission)` | un refus avant que le jeton soit examiné |
| `after_auth(admission)` | un refus une fois que le cœur a vérifié le jeton (ou n'en a trouvé aucun) |
| `public_documents()` | des documents JSON servis sans jeton, par chemin |
| `challenge(refusal)` | le `WWW-Authenticate` d'un refus |
| `routes()` | des routes Starlette, derrière la garde d'identité |
| `wrap_audit(audit)` | la destination d'audit où écrit le serveur, pour ajouter des champs à la ligne |
| `tool_registrars()` | des enregistreurs d'outils, appelés comme ceux d'un plugin d'outils |

Une extension n'élargit jamais ce que permet le cœur : une garde ne peut que refuser
(`Refusal(reason, status, error, headers, message)`), elle s'exécute après que le cœur a vérifié
le jeton, jamais à sa place, et le client n'envoie que des `GET` quoi qu'elle réponde. Un champ
qu'elle ajoute à la ligne d'audit ne prend jamais la place d'un champ du cœur. Atlas et Ranger
décident toujours de ce que l'appelant peut lire.
