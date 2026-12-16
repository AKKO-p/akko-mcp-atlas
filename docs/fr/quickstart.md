# Démarrage rapide

[English](../en/quickstart.md) · **Français**

## Démarrer un Atlas

Cette page lance le serveur contre un Atlas sur votre machine, sous un compte local, pour voir les
outils à l'œuvre. C'est un essai : le mode `service` et le `http` simple ne sont acceptés ici que
parce que le compte est local et l'adresse en boucle locale. [Déploiement](deployment.md) lance
le serveur avec les droits propres de chaque utilisateur.

Il vous faut un Atlas 2.x qui répond sur `http://localhost:21000`, avec son compte `admin` par
défaut : un conteneur d'Apache Atlas 2.1.0 ou 2.3.0, comme ceux qui ont servi à développer ce
serveur, ou le projet compose de [`integration/`](../../integration/). Atlas met quelques minutes
à démarrer ; il est prêt quand ceci répond `ACTIVE` :

```bash
curl -s -u admin:admin http://localhost:21000/api/atlas/admin/status
```

## Installer et vérifier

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

`--check` affiche les réglages effectifs, jamais le mot de passe, puis deux avertissements :
chaque requête lit Atlas sous `admin`, et aucun appelant n'est vérifié. C'est ce qu'est cet essai.
`--strict` ajoute `atlas readiness: reachable` une fois qu'Atlas répond comme un serveur actif.

## Connecter un hôte

En stdio, l'hôte démarre lui-même le serveur. Pour Claude Desktop, placez ceci dans
`claude_desktop_config.json` :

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

En HTTP, démarrez-le avec `akko-mcp-atlas` dans le shell ci-dessus, et indiquez à l'hôte
`http://localhost:3000/mcp`. Tout client MCP fonctionne : le SDK Python officiel, Cursor,
VS Code, ou un agent à vous sur n'importe quel modèle.

## Poser une question

Demandez *« Quelles tables Hive avons-nous, et que contient la première ? »* Le modèle appelle
`search_entities` avec `type_name` `hive_table`, puis `get_entity` avec un GUID obtenu, et le
serveur répond du JSON compact :

```text
{"entities":[{"guid":"3f6c...","type":"hive_table","name":"payments","qualified_name":"finance.payments@primary","status":"ACTIVE","owner":"finance-data"}],"count":1}
```

Demandez ensuite *« D'où viennent les données de cette table ? »* : `get_lineage` répond les
tables et les processus en amont. Un Atlas neuf ne contient aucune entité à lui : chargez les
données d'exemple de votre distribution d'Atlas, ou pointez le serveur vers un cluster de test,
pour en voir davantage.

## Ensuite

Lisez [Identité](identity.md) pour choisir comment le serveur joint Atlas pour chaque
utilisateur, [Déploiement](deployment.md) pour le lancer contre Knox avec l'échange de jetons, et
[Les outils](tools.md) pour ce que lit et répond chaque outil.
