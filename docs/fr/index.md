<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="../images/logo-dark.svg">
    <img src="../images/logo-light.svg" width="240" alt="akko-mcp-atlas">
  </picture>
</p>

# Documentation d'akko-mcp-atlas

[English](../en/index.md) · **Français**

akko-mcp-atlas est un serveur MCP pour le catalogue de données Apache Atlas. Par
lui, un agent cherche dans le catalogue, lit les entités, les classifications, les termes de
glossaire, les types et le lignage, avec les droits de l'utilisateur pour qui il agit, et ne
change rien. Commencez par le [démarrage rapide](quickstart.md), puis ouvrez la page qu'il vous
faut.

Ces pages décrivent `main`. La documentation d'une version se trouve à son tag.

## Apprendre

| Page | Ce qu'elle couvre |
|---|---|
| [Démarrage rapide](quickstart.md) | un Atlas local, le serveur, un hôte, une première question |
| [Compatibilité](compatibility.md) | les versions d'Atlas, de Knox et de Python, les adresses, ce que demande chaque mode |

## Faire

| Page | Ce qu'elle couvre |
|---|---|
| [Déploiement](deployment.md) | installer et lancer, les transports, à côté d'akko-mcp-trino, le conteneur, Kubernetes et OpenShift |
| [Identité](identity.md) | les trois modes d'identité, Knox et l'échange de jetons, Kerberos et `doAs`, la claim d'utilisateur, la vérification des jetons |
| [Développeurs](developers.md) | l'architecture, le développement, les plugins d'outils, les extensions |

## Consulter

| Page | Ce qu'elle couvre |
|---|---|
| [Les outils](tools.md) | les dix-huit outils, leurs arguments, leurs réponses, leurs bornes, leurs erreurs |
| [Configuration](configuration.md) | chaque variable `ATLAS_*` et `MCP_*`, avec son défaut et ses limites |
| [Sécurité](security.md) | ce que couvre la lecture seule, Atlas et Ranger d'abord, le texte non fiable du catalogue, les requêtes envoyées à Atlas |
| [Audit](audit.md) | chaque champ de la ligne d'audit, les refus, le démarrage et l'arrêt, relier un appel à Atlas et à Ranger |
| [Exploitation](operations.md) | refus, avertissements, `--check`, journaux, OpenTelemetry, santé, métriques, plusieurs instances |

## Comprendre

| Page | Ce qu'elle couvre |
|---|---|
| [Conception](conception.md) | le document de conception : ce qui est repris, l'architecture de 0.1.0, la seconde phase (l'écriture) ; sa traduction anglaise est [`design.md`](../en/design.md) |

## Fichiers de référence

Ces fichiers restent à la racine du dépôt : [`CHANGELOG.md`](../../CHANGELOG.md),
[`SECURITY.fr.md`](../../SECURITY.fr.md), [`CONTRIBUTING.fr.md`](../../CONTRIBUTING.fr.md), et le
[schéma d'audit](../audit-schema-v2.json). Le chart Helm est dans
[`charts/akko-mcp-atlas`](../../charts/akko-mcp-atlas/), la configuration d'intégration (Keycloak
et Atlas) dans [`integration/`](../../integration/).
