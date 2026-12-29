# Exploitation

[English](../en/operations.md) · **Français**

## Refus

Chaque refus porte `X-Reason` et l'id de requête, jamais le jeton. Le cœur refuse en
`401 unauthenticated` une requête sans jeton valide (absent, forgé, expiré, ou émis pour une autre
audience, celle d'Atlas comprise), et dit dans le corps quoi envoyer :

```json
{"error": "unauthenticated", "message": "this server requires a bearer token issued for it by the identity provider: send Authorization: Bearer <access token>"}
```

Quand `MCP_RESOURCE_URL` est défini, le serveur publie ses métadonnées de ressource protégée à
`/.well-known/oauth-protected-resource`, et sous le chemin de l'URL, comme
`/.well-known/oauth-protected-resource/mcp`. Les métadonnées nomment la ressource et
`MCP_OIDC_ISSUER` comme son serveur d'autorisation, et le `401` porte
`WWW-Authenticate: Bearer resource_metadata="…"`, comme le demande la spécification
d'autorisation MCP. Les gardes d'une extension ajoutent leurs propres raisons, et ses documents et
ses défis l'emportent sur ceux du cœur. Toutes les raisons qu'écrit l'audit sont dans
[Audit](audit.md#une-requête-refusée).

Un appel d'outil que refusent les limites du serveur reçoit sa réponse dans MCP, comme une erreur
d'outil (`isError: true`) dont le texte est `{"error", "kind", "hint", "retry_after_seconds"}` :
`busy` (2 s, une pause fixe) ou `rate_limited` (le délai avant qu'un appel de plus passe).

## Avertissements

Une configuration qui laisse quelque chose ouvert est signalée à trois endroits : une ligne
`WARNING` au démarrage, `--check`, et les `instructions` de l'initialisation MCP, envoyées à chaque
hôte. Le serveur avertit dans ces cas, avec ce texte :

| Condition | Avertissement |
|---|---|
| `ATLAS_IDENTITY_MODE=service` | `ATLAS_IDENTITY_MODE=service: every request reads Atlas as the account '<account>', whoever calls; Atlas and Ranger cannot tell callers apart` |
| `MCP_AUTH_ENABLED=false` | `MCP_AUTH_ENABLED=false: no caller is verified; anyone who reaches this server reads Atlas` |
| `MCP_AUTH_REQUIRED=false`, avec l'authentification active | `MCP_AUTH_REQUIRED=false: a request without a valid token is served too` |
| `MCP_JWKS_URL` hors https, avec la vérification des jetons active | `MCP_JWKS_URL=<url>: the keys that verify tokens are read over plain http, so anyone on the path could substitute them and mint accepted tokens; set an https MCP_JWKS_URL` |
| `ATLAS_TOKEN_EXCHANGE_VERIFY=false` en mode `jwt` | `ATLAS_TOKEN_EXCHANGE_VERIFY=false: the token endpoint's certificate is not verified, so the server cannot know whom it sends its client secret and the callers' tokens to; set true, or the path of a CA bundle` |
| `MCP_CALL_TIMEOUT_SECONDS=0` | `MCP_CALL_TIMEOUT_SECONDS=0: a tool call has no time budget` |
| Kerberos avec une adresse `http` vers un autre hôte (mode `service`) | `ATLAS_URL has an http address: Kerberos authenticates the account, but nothing authenticates Atlas or protects its answers without https` |
| `OTEL_PYTHON_TRACER_PROVIDER` ne nomme aucun fournisseur installé | `OTEL_PYTHON_TRACER_PROVIDER names no installed tracer provider (no OpenTelemetry SDK provides it here): ignored, and the server emits no span` (démarrage et `--check` seulement) |

Les instructions disent ensuite à un agent comment lire le catalogue en peu d'appels
([Les outils](tools.md#le-chemin-que-suit-un-agent)) et, quand un des outils du choix par défaut
n'est pas exposé, listent ceux qui le sont.

## Vérifier une configuration

`akko-mcp-atlas --check` lit la configuration comme le ferait le serveur, affiche les réglages
effectifs sans aucun secret, puis chaque ligne `WARNING:` et `PROBLEM:`, et sort avec le statut 2
si un problème empêcherait le serveur de démarrer, 0 sinon. Il n'ouvre aucun port et, par défaut,
n'envoie rien à Atlas. Avec `--strict`, il demande aussi à Atlas s'il est prêt (comme `/ready`) et
sort avec 2 quand Atlas ne répond pas comme un serveur actif :

```bash
akko-mcp-atlas --check
akko-mcp-atlas --check --strict
akko-mcp-atlas --version
```

## Audit et journaux

Le serveur écrit deux sortes de lignes sur stderr : l'audit, sur le logger `mcp.audit`
([Audit](audit.md)), et le journal technique de ses autres loggers. En stdio, stderr est ce que
garde l'hôte ; dans un pod, c'est ce que lit le collecteur du cluster. Le serveur n'envoie
lui-même aucune ligne nulle part.

### Format des journaux

`MCP_LOG_FORMAT` choisit le format de chaque ligne.

- `text`, le défaut : `NIVEAU:logger:message`. La ligne d'audit est le message de `mcp.audit`,
  elle sort donc sous la forme `INFO:mcp.audit:{...}`.
- `json` écrit chaque ligne comme un objet JSON, sans rien devant : `ts` (UTC, ISO 8601 à la
  milliseconde), `level`, `logger`, puis `msg` pour une ligne technique, ou les champs de l'audit
  au premier niveau. Les lignes d'uvicorn prennent le même format. Une exception qui accompagne
  une ligne technique est dans `exc`, sur la même ligne.

### Niveaux des journaux

`MCP_LOG_LEVEL` (`INFO`) fixe le niveau des lignes techniques. L'audit n'en dépend pas :
`mcp.audit` a son propre gestionnaire, pour que `WARNING` ou `ERROR` ne retire jamais une ligne
d'audit.

Aucun niveau n'écrit une requête, un jeton ou une valeur lue : les lignes du serveur n'en portent
jamais, et les bibliothèques qui écrivent des URL de requêtes, des corps ou des échanges Kerberos
(`httpx`, `httpcore`, `httpx2`, `httpcore2`, `urllib3`, `spnego`, `sse_starlette`) ne descendent
jamais sous `WARNING`. Les loggers du SDK MCP suivent `MCP_SDK_LOG_LEVEL` (`WARNING`) : en
`INFO` ils écrivent chaque id de session MCP, en `DEBUG` chaque requête, arguments compris.
Augmentez-le pour un diagnostic seulement ; `--check` dit ce qu'il écrit alors.

Un échec pour joindre Atlas journalise une ligne, `atlas unreachable`, mot pour mot, au plus une
fois par minute : les échecs entre deux sont comptés dans la suivante (`atlas unreachable (12
more since the last warning)`). Une adresse qui cesse de répondre est journalisée une fois, par sa position (`atlas address 2 of 2 in
ATLAS_URL did not answer in time`), jamais par son nom.

### L'adresse du client

Sans `MCP_TRUSTED_PROXIES`, `client_ip` est l'adresse du pair de la connexion TCP, quoi que dise
`X-Forwarded-For`. Derrière un ingress, un routeur ou une passerelle, réglez
`MCP_TRUSTED_PROXIES` sur leurs adresses, en CIDR. Le serveur lit alors `X-Forwarded-For` depuis
la droite, saute les proxys de confiance, et garde la première adresse qui n'en est pas un.
L'en-tête `traceparent` n'est lu que depuis un proxy de confiance.

### Télémétrie

Le serveur n'envoie rien à son éditeur ni à aucun tiers : il parle à Atlas, au fournisseur
d'identité (JWKS, échange de jetons), au KDC avec Kerberos, et, avec `MCP_OTEL=on` seulement, à
l'exportateur OpenTelemetry que fixe son opérateur. Rien d'autre.

### OpenTelemetry

`MCP_OTEL` décide si le serveur envoie des spans. Il vaut `off` par défaut.

- **`off`** : aucun span ne quitte le serveur. Le SDK MCP enveloppe chaque message dans un span à
  lui, dont le statut peut porter le message d'une exception inattendue : le serveur le retire,
  pour que rien ne soit envoyé même là où la plateforme installe et configure un SDK
  OpenTelemetry. La ligne d'audit lit toujours le contexte de trace du client.
- **`on`** : le serveur envoie ses propres spans. Il lui faut l'extra `otel`
  (`pip install 'akko-mcp-atlas[otel]'` : le SDK OpenTelemetry et son exportateur OTLP/HTTP, sans
  gRPC) ; sans lui, le serveur refuse de démarrer et `--check` dit pourquoi. Les variables
  standard fixent l'exportateur et l'échantillonnage : `OTEL_EXPORTER_OTLP_ENDPOINT` (ou
  `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`), `OTEL_EXPORTER_OTLP_HEADERS`, `OTEL_SERVICE_NAME`
  (`akko-mcp-atlas` par défaut), `OTEL_RESOURCE_ATTRIBUTES`, `OTEL_TRACES_SAMPLER`. Quand la
  plateforme a déjà installé un fournisseur de traceurs du SDK, le serveur l'utilise.

Avec `on`, le serveur envoie un span `SERVER` par requête, nommé `{mcp.method.name} {tool}` pour
un appel d'outil (`tools/call describe_catalog_table`), avec `mcp.method.name`, `mcp.protocol.version`,
`jsonrpc.request.id`, `gen_ai.operation.name` (`execute_tool`), `gen_ai.tool.name`,
`network.transport` (`tcp`, ou `pipe` en stdio), `mcp.session.id` (le condensé que garde
l'audit), `akko.mcp_atlas.request_id`, `akko.mcp_atlas.identity_mode`, et en cas d'échec
`error.type`, un code. Son parent est la trace à laquelle appartient la requête, telle que l'audit
la lit.

Un span ne porte jamais de message : son statut est `ERROR` sans description, et aucun événement
d'exception n'est enregistré. Il ne porte jamais une requête, les arguments ou le résultat d'un
outil, le sujet, l'id client ou l'adresse du client. `akko.mcp_atlas.request_id` relie un span à
la ligne d'audit, qui les contient. Aucune métrique ne passe par OpenTelemetry : Prometheus lit
`/metrics`.

### Quand la sortie des journaux casse

stderr est un tube que lit le runtime de conteneurs, ou l'hôte en stdio. Quand il n'est plus lu,
le tube se remplit. Un thread du serveur écrit chaque ligne, si bien qu'aucun appel ne l'attend
jamais :

| Ce qui arrive | `MCP_AUDIT_REQUIRED=false` (le défaut) | `MCP_AUDIT_REQUIRED=true` |
|---|---|---|
| personne ne lit stderr | les appels sont servis ; jusqu'à 8 Mio de lignes attendent, écrites dans l'ordre dès que stderr est lu de nouveau | en 5 secondes, chaque appel est refusé `audit_unavailable`, rien n'atteint Atlas, `/ready` répond 503 |
| une écriture échoue (disque plein, stderr fermé) | de même ; la ligne est retentée chaque seconde | de même, aussitôt |
| plus de 8 Mio attendent | les lignes suivantes sont perdues, comptées dans `mcp_atlas_audit_lines_dropped_total`, et leur `seq` manque | aucun appel ne s'exécute, donc aucun n'est perdu |
| stderr fonctionne de nouveau | rien à faire | les appels sont de nouveau servis, sans redémarrage |

`/health` reste à 200 dans les deux cas : redémarrer le pod ne ferait pas lire son journal.
Alertez sur `mcp_atlas_audit_stalled`, à 1 tant que l'audit ne peut pas être écrit.

## Santé et métriques

Ces points n'existent qu'avec les transports HTTP, sur le port de santé (`MCP_HEALTH_PORT`,
3001), qui ne sert aucun outil et ne demande aucun jeton.

- `/health` dit si le serveur répond encore : il surveille la boucle d'événements qui sert les
  outils, et répond `503` avec `{"status": "error", "reason": "stalled"}` dès que cette boucle n'a
  pas tourné depuis 30 secondes. Il ne touche jamais Atlas : une sonde de vivacité ne peut pas tuer
  le serveur parce qu'Atlas est lent.
- `/ready` demande `GET /api/atlas/admin/status` à chaque adresse d'`ATLAS_URL` tour à tour, avec
  le compte du serveur quand il a un mot de passe ou un jeton Knox (mode `service`), sans
  identifiants sinon. `ACTIVE` est prêt ; `PASSIVE` (le serveur de secours d'une paire en haute
  disponibilité) envoie la sonde à l'adresse suivante. Avec un compte, une adresse `ACTIVE` est
  aussi interrogée sur `GET /api/atlas/admin/version` : beaucoup de serveurs Atlas répondent au
  statut sans identifiants, la version les exige, si bien qu'un mauvais mot de passe fait échouer
  `/ready` avec `atlas_auth_failed`. Une adresse qui demande des identifiants
  que le serveur n'envoie pas (Knox devant le mode `jwt`, un défi Kerberos) est joignable, et
  tenue pour prête : la sonde ne peut pas faire plus sans appelant. La sonde tourne dans un thread
  à elle, une à la fois, attendue `MCP_READY_TIMEOUT_SECONDS` (3) au plus ; un échec est gardé
  `MCP_READY_CACHE_SECONDS` (5), un succès `MCP_READY_KEEP_SECONDS` (60), et une requête
  qu'Atlas a servie pour un outil entre-temps (un 2xx, jamais un refus) compte comme un succès. En cas d'échec,
  `/ready` renvoie `503` avec `{"status": "error", "reason": "<code>"}`, jamais ce qu'a dit Atlas :

  | Code | Sens |
  |---|---|
  | `atlas_passive` | toutes les adresses ont répondu, aucune comme `ACTIVE` |
  | `atlas_unavailable` | une réponse autre que 200, ou sans statut |
  | `atlas_auth_failed` | Atlas a refusé le compte de service (401 ou 403), ou le compte est retenu après un 401 |
  | `atlas_tls_failed` | la négociation TLS a échoué (certificat, fichier d'autorités) |
  | `atlas_timeout` | aucune réponse en `MCP_READY_TIMEOUT_SECONDS` |
  | `atlas_unreachable` | un nom qui ne se résout pas, une connexion refusée |
  | `atlas_error` | tout le reste |
  | `atlas_doas_unchecked` | mode `impersonation` : Atlas répond, mais n'a pas encore répondu au contrôle de `doAs` (un Atlas qui ne répond rien donne `atlas_unreachable`) |
  | `atlas_doas_refused` | mode `impersonation` : Atlas a répondu au contrôle, et n'honore pas `doAs` |
  | `audit_unavailable` | avec `MCP_AUDIT_REQUIRED=true`, tant que l'audit ne peut pas être écrit |

  L'exception va au journal du serveur une fois à chaque changement de raison, tout comme le
  retour à l'état prêt.

  **Un compte refusé est retenu.** Un mauvais mot de passe renvoyé par chaque sonde et chaque
  appel d'outil verrouillerait le compte dans l'annuaire derrière Atlas (une politique de
  verrouillage LDAP ou Active Directory compte les authentifications échouées). Après un `401` à
  une requête envoyée avec le compte du serveur (Basic ou un jeton Knox), le serveur n'envoie plus
  rien avec ce compte : 60 secondes la première fois, puis deux fois plus après chaque nouveau
  refus, jusqu'à 15 minutes. Les outils répondent `refused` sans interroger Atlas, `/ready` répond
  `atlas_auth_failed` et `mcp_atlas_account_held` vaut 1. À la fin de la retenue, une seule
  requête essaie le compte (elle attend `ATLAS_TIMEOUT_SECONDS` au plus) ; toute réponse
  qui prouve que le compte a été authentifié le libère : un 2xx, ou un 4xx autre que 401 et 407
  (un 403 ou un 404 à l'essai compris). Un changement du fichier du secret (`ATLAS_PASSWORD_FILE`,
  `ATLAS_KNOX_TOKEN_FILE`, un Secret Kubernetes renouvelé) le libère aussitôt : un mot de passe
  corrigé est essayé sans attendre. Un secret donné dans une variable simple ne change qu'au
  redémarrage. Le journal le dit une fois, en `ERROR` : `atlas refused the server's account (401):
  check ATLAS_USER and its password, or the Knox token`. Un `403` ne retient pas le compte : Atlas
  l'a authentifié et refuse un objet ou le `doAs` d'un appelant. Kerberos et le mode `jwt` n'ont
  pas de tel compte à retenir.

  **Prêt ne veut pas dire servi.** Deux cas laissent `/ready` prêt alors que les outils
  échouent ; ils ont été vus derrière une passerelle Knox devant un Atlas 2.1 livré dans une
  distribution Hadoop :

  - mode `jwt` derrière Knox : la sonde n'envoie pas d'identifiants, Knox répond `401` avant de
    joindre Atlas, et un `401` est pris pour joignable. Atlas arrêté, ou hors de portée de Knox,
    reste prêt ; les appels d'outils répondent `unavailable`.
  - un compte de service qu'Atlas authentifie mais refuse (`403` sur les entités, aucun rôle
    dans sa politique d'autorisation) : le statut et la version répondent `200`, le compte n'est
    pas retenu, et les appels d'outils répondent `permission`.

  `/ready` dit que le chemin vers Atlas répond, pas que les appels réussissent. Pour voir ces
  cas, surveillez `mcp_atlas_requests_total` avec `outcome="unavailable"` et
  `outcome="refused"` face à `outcome="ok"`, et `mcp_atlas_tool_calls_total{outcome="error"}` ;
  appel par appel, les lignes d'audit `tool_call` avec `"ok": false` et `error` à
  `AtlasUnavailable` (le genre `unavailable` que l'outil répond), `AtlasRefused` ou un code
  d'Atlas `ATLAS-403-...` (le genre `permission`). Alertez sur leur hausse, pas sur `/ready` seul.
- `/metrics` expose, au format Prometheus :

  | Métrique | Étiquettes | Ce qu'elle compte |
  |---|---|---|
  | `mcp_atlas_requests_total` | `outcome` : `ok`, `not_found`, `bad_request`, `refused`, `too_large`, `unavailable` | requêtes envoyées à Atlas pour les outils |
  | `mcp_atlas_request_duration_seconds` | | latence d'une requête à Atlas, toutes les adresses essayées comprises |
  | `mcp_atlas_failovers_total` | | requêtes qu'une autre adresse d'`ATLAS_URL` a reprises |
  | `mcp_atlas_token_exchanges_total` | `result` : `cached`, `exchanged`, `refused`, `failed` | jetons pour Atlas obtenus par le mode `jwt` |
  | `mcp_atlas_tool_calls_total` | `tool`, `outcome` : `ok`, `error`, `timeout`, `cancelled`, `refused` | appels d'outils, d'après leurs lignes d'audit |
  | `mcp_atlas_tool_call_duration_seconds` | `tool` | durée d'un appel d'outil (seaux de 0,01 à 300 s) |
  | `mcp_atlas_tool_call_rows` | `tool` | éléments qu'un appel a renvoyés (1, 10, 100, 1000, 10000) |
  | `mcp_atlas_tool_answers_truncated_total` | `tool`, `reason` : `limit`, `bytes` | réponses d'outil coupées, par une borne de l'outil ou par leur taille |
  | `mcp_atlas_tool_calls_in_flight` | | appels d'outils en cours dans le processus |
  | `mcp_atlas_request_refusals_total` | `reason` | requêtes refusées avant qu'un outil s'exécute, par la raison de leur ligne d'audit, `request_header_timeout` compris |
  | `mcp_atlas_ready_checks_total` | `result` | sondes de disponibilité, `ready` ou le code |
  | `mcp_atlas_account_held` | | 1 tant que le compte du serveur est retenu après un 401, 0 sinon |
  | `mcp_atlas_jwks_fetches_total` | `result` : `ok`, `failed` | lectures du JWKS |
  | `mcp_atlas_jwks_up` | | 0 après une lecture échouée du JWKS, 1 après une bonne |
  | `mcp_atlas_trace_context_invalid_total` | | valeurs de `traceparent` ignorées car non valides |
  | `mcp_atlas_audit_lines_total` | `event` | lignes d'audit écrites |
  | `mcp_atlas_audit_write_failures_total` | | lignes d'audit dont la première écriture a échoué |
  | `mcp_atlas_audit_lines_dropped_total` | | lignes d'audit perdues |
  | `mcp_atlas_audit_stalled` | | 1 tant que l'audit ne peut pas être écrit |
  | `mcp_atlas_build_info` | `version`, `identity_mode`, `transport` | 1 |

  `tool` est un outil que le serveur a exposé au démarrage, ceux d'un plugin compris, ou `other`.
  Aucune étiquette ne nomme un appelant, une application, une entité ou une valeur : par
  appelant, lisez les lignes d'audit. Les requêtes propres de la sonde de disponibilité ne sont pas
  comptées dans `mcp_atlas_requests_total`.

## Plusieurs instances et un arrêt propre

Avec `MCP_STATELESS_HTTP=true` (le défaut), le HTTP streamable sert chaque requête seule, sans
session : toute réplique répond à tout client, et aucune affinité n'est nécessaire. Avec `false`,
ou avec `sse`, une session vit dans un processus, et un client d'une révision 2025 a besoin d'une
affinité vers une réplique ; une requête qui nomme une session que détient une autre réplique
reçoit `404` (`session_invalid`).

Sur SIGTERM, en HTTP, le serveur continue de servir pendant `MCP_SHUTDOWN_DELAY_SECONDS` (5),
chaque réponse fermant sa connexion, pour que le répartiteur de charge et les clients passent aux
autres répliques ; puis les appels en cours ont `MCP_SHUTDOWN_TIMEOUT_SECONDS` (le budget d'un
appel, 60 par défaut) pour finir, après quoi leurs requêtes Atlas sont annulées et le serveur
sort, en écrivant sa ligne `server_stop`. Donnez au pod un `terminationGracePeriodSeconds`
supérieur à la somme. En stdio, SIGTERM et Ctrl+C annulent aussitôt les appels en cours.

Chaque réplique garde ses propres seaux de limites de débit, ses propres jetons échangés et son
propre cache JWKS. `MCP_MAX_CONCURRENT_CALLS` (32) borne les appels d'un processus,
`ATLAS_MAX_CONCURRENT_REQUESTS` (16) ses requêtes à Atlas ; une réponse d'Atlas est gardée en
mémoire jusqu'à `ATLAS_MAX_RESPONSE_BYTES` (4 Mio) pendant sa mise en forme : dimensionnez la
mémoire d'un pod pour les requêtes qu'il exécute à la fois.

## Mettre à jour

[CHANGELOG.md](../../CHANGELOG.md) dit ce que change chaque version.

De la 0.1.0 à la 0.2.0, tous les réglages gardent leur nom. Deux points à vérifier :

- `get_relationship` n'est plus exposé par défaut. Si un agent s'en sert, réglez
  `MCP_TOOLS=get_relationship` (chart : `server.tools`).
- Un serveur qui choisit ses outils par groupe (`MCP_TOOLSETS`) reçoit ceux ajoutés au groupe :
  `get_catalog_overview` dans `search` ; `get_entities`, `list_catalog_tables` et
  `describe_catalog_tables` dans `entity`. `MCP_EXCLUDE_TOOLS` en retire un. Les nombres de
  `get_catalog_overview` comptent aussi les entités que l'appelant ne peut pas lire, mais pas les
  types dont il ne peut pas lire la définition.
