<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/AKKO-p/akko-mcp-atlas/main/docs/images/logo-dark.svg">
    <img src="https://raw.githubusercontent.com/AKKO-p/akko-mcp-atlas/main/docs/images/logo-light.svg" width="280" alt="akko-mcp-atlas">
  </picture>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/version-0.1.0-blue" alt="Version">
  <img src="https://img.shields.io/badge/python-3.12%20%7C%203.13-blue" alt="Python">
  <img src="https://img.shields.io/badge/MCP-streamable--http%20%7C%20sse%20%7C%20stdio-blue" alt="MCP">
  <img src="https://img.shields.io/badge/coverage-100%25-brightgreen" alt="Couverture">
  <img src="https://img.shields.io/badge/license-Apache%202.0-green" alt="Licence">
  <img src="https://img.shields.io/badge/status-alpha-orange" alt="Statut">
</p>

# akko-mcp-atlas

[English](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/README.md) · **Français**

**Donnez à vos agents IA un accès en lecture seule au catalogue Apache Atlas, avec les droits propres de chaque utilisateur.**

akko-mcp-atlas est un serveur [MCP](https://modelcontextprotocol.io) pour le catalogue de
données Apache Atlas. Un agent peut s'en servir pour chercher dans le catalogue,
lire une entité, décrire une table par son nom Trino avec ses colonnes, ses classifications et ses
termes de glossaire, suivre le lignage, et lire les glossaires, les types et les relations. Tous
les outils lisent : le serveur n'envoie à Atlas que des requêtes `GET`. Par défaut, chaque requête
atteint Atlas sous l'utilisateur pour qui agit l'agent. Le serveur vérifie le jeton de
l'utilisateur, qui doit être émis pour ce serveur, puis obtient du fournisseur d'identité un jeton
distinct pour Knox (échange de jetons OAuth 2.0) ; le jeton propre de l'utilisateur n'atteint
jamais Atlas. Atlas, et Ranger derrière lui, décident alors de ce que cet utilisateur peut lire.
Les réponses sont bornées et nettoyées, et chaque appel laisse une ligne d'audit.

## Pourquoi

Un agent qui travaille sur une plateforme de données doit savoir ce que signifient les données :
quelle table contient les clients, quelles colonnes sont des données personnelles, quel terme de
glossaire définit « compte actif », d'où viennent les données d'une table. Atlas le sait. Ce
serveur en donne à un agent une surface petite et prévisible : dix-neuf outils dont un modèle
comprend les descriptions, des réponses aux limites strictes, un texte du catalogue traité comme
une donnée non fiable, et aucun moyen de changer le catalogue par lui. Il ne décide pas des
accès : Atlas et Ranger décident pour chaque utilisateur avec les politiques qu'ils ont déjà, ou,
en mode `service`, pour le compte que vous lui donnez.

## Fonctionnalités

- **Lecture seule par construction.** Le client Atlas n'envoie que des `GET`. Chaque argument est
  validé (un GUID, un nom de type, une longueur, une borne) et entre dans le chemin comme un
  segment encodé : aucun argument n'atteint un autre point. Chaque outil est annoté
  `readOnlyHint` et `idempotentHint`. L'écriture (classifier, affecter des termes, modifier des
  descriptions) est prévue pour une version ultérieure, désactivée par défaut ;
  `MCP_READ_ONLY=false` est refusé aujourd'hui.
- **Les droits de chaque utilisateur par défaut.** En mode `jwt`, le défaut, le serveur échange
  le jeton vérifié de l'appelant (RFC 8693) contre un jeton dont Knox accepte l'audience, envoyé
  en `Bearer` ; il ne détient aucun compte à lui. En mode `impersonation`, il s'authentifie avec
  son propre principal Kerberos et son keytab, et demande à Atlas de servir chaque requête au nom
  de l'appelant (`doAs`). Dans les deux, https est exigé.
- **Une identité, seulement si elle est nommée.** En mode `service`, chaque requête lit Atlas
  sous un compte (Basic, un jeton Knox ou Kerberos) : Atlas et Ranger ne distinguent plus les
  appelants. Il n'est jamais choisi par défaut, et le serveur le dit au démarrage, dans `--check`
  et à chaque hôte.
- **Aucune session, aucune surprise.** Aucun cookie n'est gardé (un `ATLASSESSIONID` servirait la
  session d'un appelant à un autre, `doAs` ignoré), aucune redirection n'est suivie hors
  d'`ATLAS_URL`, les proxys de l'environnement ne sont pas lus, et l'en-tête CSRF d'Atlas est
  envoyé.
- **Réponses bornées.** Les réponses d'Atlas sont lues en flux et plafonnées
  (`ATLAS_MAX_RESPONSE_BYTES`) ; une réponse à l'agent est plafonnée (`MCP_MAX_RESULT_BYTES`),
  ses listes coupées par la fin et comptées, avec `truncated` et `truncated_reason`. Les pages,
  la profondeur du lignage et les textes sont bornés aussi.
- **Le texte du catalogue n'est pas fiable.** Les caractères invisibles et de contrôle sont
  retirés de ce que contient Atlas, les textes sont coupés, et la description de chaque outil
  demande au modèle de lire le texte du catalogue comme une donnée, jamais comme une instruction.
- **Noms Trino.** `describe_catalog_table` prend `catalogue.schéma.table` et lit
  `schéma.table@cluster` par `ATLAS_CLUSTERS` ; chaque entité de table répond ses `trino_names`.
  Un agent passe d'[akko-mcp-trino](https://github.com/AKKO-p/akko-mcp-trino) au catalogue et
  retour sans deviner.
- **Tout modèle.** Les schémas des outils n'utilisent pas `anyOf`, et chaque réponse est du JSON
  envoyé une fois, en texte : les modèles de Mistral, entre autres, appellent les outils tels
  qu'écrits.
- **Une ligne d'audit par appel, et par refus.** Indexée par `X-Request-Id`, numérotée, sans
  jamais le jeton ni le texte d'une requête : qui a appelé quel outil, d'où, sous quel utilisateur
  Atlas, quelles entités ont été servies, avec quelle issue. Aucune télémétrie n'est envoyée nulle
  part.
- **Exploitable.** `--check`, `/health`, `/ready`, des métriques Prometheus, des spans
  OpenTelemetry sur demande, des limites de débit par appelant et par application, un arrêt
  propre sur SIGTERM, un chart Helm, des images Debian et UBI 9, des versions signées.

## Essayer

Avec un Atlas qui répond sur `http://localhost:21000` avec son compte `admin` (un conteneur local
suffit), un essai sous un compte, en boucle locale :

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

Le [démarrage rapide](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/docs/fr/quickstart.md)
connecte un hôte et pose une première question ;
[Déploiement](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/docs/fr/deployment.md) lance le
serveur avec les droits de chaque utilisateur, via Knox.

## Documentation

Ces pages décrivent `main`. La documentation d'une version se trouve à son tag.

| Page | Ce qu'elle couvre |
|---|---|
| [Démarrage rapide](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/docs/fr/quickstart.md) | un Atlas local, le serveur, un hôte, une première question |
| [Compatibilité](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/docs/fr/compatibility.md) | versions d'Atlas, de Knox et de Python, les adresses, ce que demande chaque mode |
| [Déploiement](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/docs/fr/deployment.md) | installer et lancer, les transports, à côté d'akko-mcp-trino, le conteneur, Kubernetes |
| [Identité](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/docs/fr/identity.md) | les trois modes d'identité, Knox et l'échange de jetons, Kerberos et `doAs`, la vérification des jetons |
| [Les outils](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/docs/fr/tools.md) | les dix-neuf outils, leurs arguments, leurs réponses, leurs erreurs |
| [Configuration](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/docs/fr/configuration.md) | chaque variable `ATLAS_*` et `MCP_*`, avec son défaut et ses limites |
| [Sécurité](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/docs/fr/security.md) | ce que couvre la lecture seule, Atlas et Ranger d'abord, le texte non fiable, vérifier une version |
| [Audit](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/docs/fr/audit.md) | chaque champ de la ligne d'audit, les refus, relier un appel à Atlas et à Ranger |
| [Exploitation](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/docs/fr/operations.md) | avertissements, journaux, OpenTelemetry, santé, métriques, plusieurs instances |
| [Développeurs](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/docs/fr/developers.md) | l'architecture, les plugins d'outils, les extensions |
| [Conception](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/docs/fr/conception.md) | le document de conception, et la seconde phase : l'écriture |

La documentation existe aussi [en anglais](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/docs/en/index.md).
Les fichiers de référence restent à la racine : [`CHANGELOG.md`](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/CHANGELOG.md)
et [`SECURITY.fr.md`](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/SECURITY.fr.md).

## Compatibilité

| | Pris en charge |
|---|---|
| Python | 3.12, 3.13 |
| Apache Atlas | 2.1 à 2.4, API REST v2, `GET` seulement ; via Knox (`https://<knox>:8443/gateway/<topologie>/atlas`) ou en direct (`https://<hôte>:21443`, `http://<hôte>:21000`) |
| Fournisseurs d'identité | tout fournisseur OIDC qui publie un JWKS ; l'échange de jetons OAuth 2.0 (RFC 8693) pour le mode `jwt` par défaut, comme Keycloak |
| MCP | transports `streamable-http`, `sse` et `stdio`, par le SDK officiel `mcp` |
| Modèles | tous : le serveur ne parle jamais à un modèle |

## Contribuer

Les contributions sont bienvenues. Voir [CONTRIBUTING.fr.md](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/CONTRIBUTING.fr.md)
pour les règles de base (les tests d'abord, 100 % de couverture, le serveur ne décide pas des
accès, refuser dans le doute), et [SECURITY.fr.md](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/SECURITY.fr.md)
pour signaler une vulnérabilité en privé.

## À propos d'AKKO

akko-mcp-atlas est construit et maintenu par [AKKO](https://akko-ai.com), un projet français qui
travaille sur l'accès gouverné des agents IA aux données d'entreprise, là où les données vivent
déjà, sur les plateformes et les fournisseurs d'identité que les organisations exploitent déjà.

**Maintenu par :** AKKO ([contact@akko-ai.com](mailto:contact@akko-ai.com)) ·
**Tickets :** [github.com/AKKO-p/akko-mcp-atlas/issues](https://github.com/AKKO-p/akko-mcp-atlas/issues)

## Licence

Apache 2.0. Voir [LICENSE](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/LICENSE) et
[NOTICE](https://github.com/AKKO-p/akko-mcp-atlas/blob/main/NOTICE).
