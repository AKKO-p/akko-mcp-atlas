# Conception d'akko-mcp-atlas

Ce document est le point de départ du projet :

- ce que propose akko-mcp-trino, ses providers en particulier ;
- ce qu'on reprend de chaque source ;
- l'architecture retenue pour la version 0.1.0, en lecture seule.

L'écriture viendra dans une seconde phase (voir la dernière section).

## 1. Ce qu'offre akko-mcp-trino

akko-mcp-trino (0.10.2, Apache-2.0) est un serveur MCP en lecture seule pour Trino. Il repose sur le SDK MCP officiel (`mcp` 2.x), Starlette et uvicorn.

Son cœur est générique. Les modules qui ne touchent pas à Trino sont :

| Module | Rôle |
|---|---|
| `auth` | Vérification JWT par JWKS : signature, `iss`, `aud`, `exp`. Fail-closed. Cache des clés, une lecture à la fois, bornée en temps. |
| `identity` | L'appelant vérifié et son jeton, dans des ContextVar par requête. |
| `audit` | Une ligne JSON par appel et par refus. Clé `X-Request-Id`. Ni jeton ni texte de requête. Numérotée (`instance`, `seq`) et bornée à 15 000 octets. |
| `middleware` | Middleware ASGI pur : id de requête, adresse cliente (proxys de confiance), garde d'identité, refus audités. |
| `execution` | `CallGate` : limites de débit par appelant et par application, borne d'appels simultanés (refus `busy`), budget de temps, annulation quand le client part. |
| `metrics`, `health` | Prometheus `/metrics`, `/health`, `/ready` avec cache. |
| `http_limits`, `shutdown` | Délais d'en-têtes et de corps, 413, arrêt propre sur SIGTERM. |
| `logs`, `log_writer` | Logs texte ou JSON ; un audit qui ne bloque jamais la boucle et que `MCP_AUDIT_REQUIRED` peut exiger. |
| `spans`, `otel` | Spans OpenTelemetry du serveur seulement (`MCP_OTEL=on`). |
| `bounded_http`, `token_exchange` | Échanges avec le fournisseur d'identité bornés en temps et en taille ; Token Exchange RFC 8693 avec cache et dédoublonnage. |
| `lifecycle` | Lignes `server_start` et `server_stop`, avec l'empreinte SHA-256 de la configuration, sans secret. |
| `extensions`, `plugins` | Points d'extension par entry points : une extension peut refuser, jamais élargir. |

### 1.1 Les providers

akko-mcp-trino définit un protocole `ContextProvider` (`akko_mcp_trino.context`). Il ajoute aux réponses de `describe_table`, `describe_schema` et `search_columns` des métadonnées métier : descriptions, termes de glossaire, classifications, propriétés et propriétaire. Deux implémentations existent.

**`file`** est dans le cœur. Il lit un fichier JSON ou YAML local de descriptions par table et par colonne, relu sur SIGHUP. Il est utile pour un démarrage sans catalogue. Rien n'y est réutilisable pour Atlas.

**`atlas`** est le paquet `akko-mcp-trino-atlas`, publié avec le cœur. C'est la base la plus riche pour notre projet :

- **Client HTTP (`client.py`).**
  - Plusieurs adresses `ATLAS_URL` pour la haute disponibilité, avec bascule. Une adresse muette est écartée et signalée une fois, par sa position seulement.
  - Les redirections ne sont suivies qu'entre ces adresses.
  - 401 ou 403 : refus immédiat, sans réessai, pour ne jamais verrouiller le compte.
  - 5xx ou erreur de transport : on passe à l'adresse suivante.
  - Corps lu en flux et borné après décompression (`ATLAS_MAX_RESPONSE_BYTES`), gzip et deflate seulement.
  - Les codes « n'existe pas » d'Atlas sont reconnus (`ATLAS-404-00-005`, `-009`, `ATLAS-400-00-014`), ainsi que les objets refusés au compte (`ATLAS-403-00-001`).
  - `trust_env=False`, `X-XSRF-HEADER` envoyé, aucun secret ni adresse dans les messages d'erreur.
- **Kerberos (`spnego.py`).** SPNEGO via pyspnego, keytab chargé dans un cache `MEMORY:`, négociations dans des threads dédiés, KDC injoignable distingué d'un refus.
- **Réglages (`settings.py`).**
  - Validation qui échoue au démarrage sans jamais citer un secret.
  - Secrets en `_FILE`, relus à la rotation.
  - Refus de démarrer avec un mot de passe ou un jeton Knox sur http.
- **Correspondance Trino ↔ Atlas (`provider.py`).** `catalog.schema.table` correspond à `schema.table@<cluster>` via `ATLAS_CLUSTERS` et `ATLAS_TABLE_TYPES`. Les entités et relations non `ACTIVE` sont ignorées.
- **Tests.**
  - Rejeu d'enregistrements anonymisés d'Atlas 2.1 et 2.4.
  - Faux SPNEGO.
  - Tests de contrat.

### 1.2 Les modules (extensions)

| Module | Rôle | Pour Atlas |
|---|---|---|
| `token-policy` | Exige des scopes ou des rôles du jeton, par outil. | Utile ; prévu en 0.2. |
| `fingerprint-audit` | Ajoute une empreinte du jeton à l'audit. | Facile à porter ; 0.2. |
| `trino-tags` | Étiquettes client Trino. | Sans objet. |

## 2. Couverture et règles de sûreté

Ce dont un agent a besoin d'un catalogue fixe la couverture :

- **outils :** recherche basique et DSL, entité par GUID ou par attribut unique, lignage, glossaires et termes, types, relations, audit d'entité, version du serveur ;
- **les questions d'un agent :** trouver une table par son nom, lire sa description, ses colonnes, ses classifications, ses termes et son lignage.

Chaque règle ci-dessous répond à un défaut qu'un serveur de catalogue ouvert aux agents ne doit pas avoir :

| Règle | Comment akko-mcp-atlas la tient |
|---|---|
| Aucune valeur ne sort de son chemin | GUID validé par expression régulière ; tout segment encodé avec `quote(safe="")` |
| Aucun paramètre n'est injecté par une valeur | Validation stricte, paramètres passés par `params=` seulement |
| Un refus n'est jamais renvoyé | Aucun réessai sur 4xx ; bascule d'adresse sur 5xx ou transport seulement |
| Rien n'écrit | Lecture seule ; `readOnlyHint`, `idempotentHint` et `openWorldHint` sur chaque outil |
| Aucun secret n'atteint un journal | Secrets en `_FILE`, jamais journalisés ni dans l'audit, empreinte de configuration sans secret |
| Tout est observé | Audit, Prometheus, `/health`, `/ready`, OpenTelemetry |
| Les appels parallèles ne sont pas sérialisés | httpx asynchrone, borne `ATLAS_MAX_CONCURRENT_REQUESTS` |
| Toute liste et toute réponse sont bornées | Bornes configurables et réponse plafonnée en octets avec `truncated_reason` |
| Chaque réponse a une forme testée | Sorties structurées testées contre Atlas 2.1 et 2.3 |
| Tout modèle peut appeler les outils | Paramètres simples (chaînes, entiers, énumérations), sans `anyOf` |

## 3. Architecture d'akko-mcp-atlas 0.1.0

```
client MCP ── HTTP (streamable-http, sse) ou stdio
   │
   ▼
middleware ASGI : request id, IP, garde JWT (JWKS), limites HTTP, audit des refus
   │
   ▼
CallGate : débit par appelant et par client, slots (busy), budget, annulation
   │
   ▼
outils (lecture seule) ── mise en forme bornée et nettoyée
   │
   ▼
AtlasClient : adresses HA, bascule, corps borné, codes Atlas
   │   identité par appel :
   │     jwt           → Bearer <jeton échangé RFC 8693>  (Knox JWTProvider)
   │     impersonation → SPNEGO du compte du serveur + doAs=<sujet vérifié>
   │     service       → Basic, jeton Knox ou Kerberos (un seul compte)
   ▼
Apache Atlas (direct ou via Knox)
```

### 3.1 Identité (`ATLAS_IDENTITY_MODE`)

**`jwt` (défaut).**

- Le jeton de l'appelant, émis pour ce serveur, est échangé auprès du fournisseur d'identité (RFC 8693) contre un jeton dont l'audience est Knox.
- Knox (fournisseur `JWTProvider` de la topologie) vérifie ce jeton, puis Atlas et Ranger décident pour cet utilisateur.
- Jamais de transmission directe du jeton de l'appelant (*no token passthrough*).
- Un jeton accepté par Knox ne peut pas ouvrir ce serveur : l'audience est refusée au démarrage si elle se recoupe.

**`impersonation`.**

- Le serveur s'authentifie en Kerberos avec son keytab et ajoute `doAs=<sujet vérifié>`.
- Atlas l'autorise via `atlas.proxyuser.<compte>.hosts|users|groups`, comme Knox.
- Le nom vient du jeton vérifié (`MCP_JWT_USER_CLAIM`), jamais d'un argument d'outil. Il doit correspondre à `[A-Za-z0-9._@-]`, sinon l'appel est refusé.

**`service`, seulement s'il est nommé.**

- Un seul compte : `ATLAS_AUTH=basic|knox|kerberos`.
- Un avertissement est donné au démarrage, dans `--check` et aux hôtes MCP.

**Cookies.** Aucun cookie de session `ATLASSESSIONID` n'est conservé. Une session ouverte pour un utilisateur ne doit jamais servir à un autre : Atlas reprend l'utilisateur de la session et ignorerait `doAs`.

### 3.2 Outils (lecture seule)

| Groupe (`MCP_TOOLSETS`) | Outils |
|---|---|
| `search` | `search_entities` (recherche basique : type, texte, classification, terme, pagination ; propriétaire, label, date de modification, ce qui manque), `search_dsl` (DSL borné en longueur), `get_catalog_overview` (décomptes) |
| `entity` | `get_entity`, `get_entities` (plusieurs GUID), `get_entity_by_name`, `list_catalog_tables` (les tables d'un schéma), `describe_catalog_table` (nom Trino `catalog.schema.table`), `describe_catalog_tables` (plusieurs), `get_entity_classifications`, `get_entity_audit` |
| `lineage` | `get_lineage` (profondeur et nœuds bornés) |
| `glossary` | `list_glossaries`, `get_glossary`, `get_term` |
| `types` | `list_types`, `get_type` |
| `relationship` | `get_relationship` (non exposé par défaut : aucun outil ne répond le GUID qu'il demande) |
| `admin` | `get_server_info` (version) |

Règles communes :

- Chaque outil porte `readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true` et `openWorldHint=false`.
- Paramètres simples, sans `anyOf`.
- Le texte venu d'Atlas (descriptions, noms) n'est pas fiable. Les caractères de contrôle, bidi et de largeur nulle sont retirés, puis le texte est coupé (`MCP_TEXT_CHARS`).
- La réponse JSON est plafonnée (`MCP_MAX_RESULT_BYTES`). Au-delà, les listes sont coupées, et `truncated` et `truncated_reason` le disent.
- Les noms complets sont partagés avec akko-mcp-trino. `describe_catalog_table` accepte `catalog.schema.table` et chaque table répond aussi `trino_names` (la liste de ses noms Trino) quand `ATLAS_CLUSTERS` permet la correspondance.
- Erreurs : `{"error", "kind"}`, avec les types `not_found`, `permission`, `invalid_argument`, `unavailable`, `time_budget`, `busy`, `rate_limited` et `too_large`.

### 3.3 Supervision

- **Audit.** Ligne `tool_call` avec `atlas_user` (l'utilisateur vu par Atlas), `identity_mode`, `query_sha256` (pour le DSL et la recherche, jamais le texte), `entities` (GUIDs lus, bornés), `rows`, `truncated` et la trace W3C. Lignes `refused`, `server_start` et `server_stop`.
- **Métriques.** `mcp_atlas_requests_total{outcome}`, `mcp_atlas_request_duration_seconds`, `mcp_atlas_tool_calls_total`, les refus, le JWKS et `build_info`.
- **`/ready`.** Interroge `admin/status` de chaque adresse : `ACTIVE` est prêt, `PASSIVE` (le secours d'une paire HA) passe à l'adresse suivante. Le compte du serveur n'est envoyé que s'il est Basic ou un jeton Knox, jamais en Kerberos ni en mode `jwt`, où un 401 ou 403 prouve qu'Atlas répond. Avec un compte, une adresse active est aussi interrogée sur `admin/version`, qui exige des identifiants quand le statut peut s'en passer : un mauvais mot de passe se voit. Avec cache.
- **Un compte refusé est retenu.** Après un 401 au compte du serveur, plus rien n'est envoyé avec lui pendant 60 s, puis deux fois plus après chaque refus jusqu'à 15 min, ou jusqu'au changement de son fichier de secret : aucun mauvais mot de passe ne verrouille le compte dans l'annuaire derrière Atlas.

### 3.4 Qualité (alignée sur akko-mcp-trino)

- Python ≥ 3.12, testé en 3.12 et 3.13.
- Couverture de 100 % en lignes et en branches.
- ruff (E, F, I, W, D pour le paquet), mypy, pip-audit, licences sans GPL ni AGPL.
- Verrous pip-compile avec empreintes.
- Images Docker et UBI 9 : racine en lecture seule, utilisateur non root (uid 10001 pour l'image Debian, 1001 pour UBI 9, compatible avec l'uid arbitraire d'OpenShift).
- Chart Helm, CI GitHub Actions, release signée (cosign, SBOM, provenance), intégration Keycloak + Atlas lancée chaque nuit (`watch.yml`).
- Documentation EN et FR à parité, vérifiée par test.

## 4. Seconde phase : l'écriture

Elle n'est pas dans la 0.1.0. Le socle la prépare déjà :

- des groupes d'outils séparés (`MCP_TOOLSETS`) ;
- `MCP_READ_ONLY=true` par défaut ;
- l'identité réelle de l'appelant, pour qu'Atlas et Ranger décident.

On envisage en 0.2 :

- des outils d'écriture en groupe `write`, désactivés par défaut ;
- l'annotation `destructiveHint` ;
- une confirmation par élicitation MCP ;
- un audit qui garde l'empreinte du corps envoyé.
