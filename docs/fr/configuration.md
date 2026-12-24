# Configuration

[English](../en/configuration.md) · **Français**

Le serveur lit tous ses réglages dans l'environnement ; rien n'est codé en dur. Une extension lit
ses propres variables dans le même environnement. `akko-mcp-atlas --check` affiche la
configuration effective, jamais un secret. Une « erreur de démarrage » ci-dessous signifie que le
serveur refuse de démarrer et dit pourquoi.

Un réglage booléen ne prend que `true` ou `false`, quelles que soient la casse et les espaces
autour. Toute autre valeur (`1`, `yes`, une faute de frappe) est une erreur de démarrage, et
`--check` nomme la variable, la valeur reçue et les valeurs permises : un réglage qui protège le
serveur n'est jamais lu comme désactivé par accident. Un nombre de secondes est un nombre fini :
`nan` et `inf` sont des erreurs de démarrage.

Les réglages forment deux familles. Les variables `ATLAS_*` décrivent la connexion à Atlas et
l'identité sous laquelle il est lu ; elles sont vérifiées une fois au démarrage, et leurs messages
ne nomment jamais une adresse, un proxy ou un secret. Les variables `MCP_*` décrivent le serveur
lui-même : la porte d'entrée, les outils et leurs bornes, l'audit et le processus.

## Atlas

| Variable | Rôle | Défaut |
|---|---|---|
| `ATLAS_URL` | l'adresse d'Atlas, ou plusieurs adresses séparées par des virgules pour une paire en haute disponibilité : via Knox, `https://<knox>:8443/gateway/<topologie>/atlas` ; en direct, `https://<hôte>:21443` (TLS) ou `http://<hôte>:21000`. Le serveur ajoute lui-même `/api/atlas/...`. Chaque adresse est une URL `http` ou `https` avec un hôte, sans identifiants, requête ni fragment ; un `/` final est retiré. Voir [Compatibilité](compatibility.md#adresses) | aucun (obligatoire) |
| `ATLAS_IDENTITY_MODE` | qui Atlas voit : `jwt`, `impersonation` ou `service` (voir [Identité](identity.md)). Une valeur inconnue ou vide est une erreur de démarrage | `jwt` |
| `ATLAS_AUTH` | comment le serveur authentifie ses propres requêtes : `kerberos` en `impersonation` (obligatoire) ; `basic`, `knox` ou `kerberos` en `service`. Doit rester vide en `jwt`, qui ne détient aucun compte | `basic` en `service` |
| `ATLAS_USER` | `service` avec `basic` : le compte Atlas | aucun |
| `ATLAS_PASSWORD`, `ATLAS_PASSWORD_FILE` | `service` avec `basic` : son mot de passe, ou le chemin d'un fichier qui le contient. Le fichier est relu à sa rotation (nouveau fichier, nouvelle date ou nouvelle taille) ; une rotation vers un fichier vide garde la dernière bonne valeur et journalise un avertissement. Refusé quand une adresse d'`ATLAS_URL` est en `http` simple vers un autre hôte | aucun |
| `ATLAS_KNOX_TOKEN`, `ATLAS_KNOX_TOKEN_FILE` | `service` avec `knox` : un jeton Knox, envoyé en `Authorization: Bearer`, ou le chemin d'un fichier qui le contient, relu à sa rotation. Refusé avec `ATLAS_USER` ou `ATLAS_PASSWORD`, et en `http` simple vers un autre hôte | aucun |
| `ATLAS_PRINCIPAL`, `ATLAS_KEYTAB` | `kerberos` : le principal du serveur et le chemin de son keytab, qui doit être lisible. Demande l'extra `kerberos` (`pyspnego`) ; refusé avec tout réglage `basic` ou `knox` | aucun (obligatoire avec `kerberos`) |
| `ATLAS_SPN` | `kerberos` : le principal de service d'Atlas, sous la forme `<service>@<hôte>` (comme `HTTP@atlas.example.com`) | `HTTP@<hôte de la requête>` |
| `ATLAS_CA_BUNDLE` | le chemin d'un fichier d'autorités (PEM) pour vérifier le certificat d'Atlas. Aucun réglage ne désactive la vérification des certificats | le magasin du système |
| `ATLAS_PROXY` | un proxy `http` ou `https` pour les requêtes vers Atlas. `HTTP_PROXY`, `HTTPS_PROXY` et `.netrc` de l'environnement ne sont jamais lus. À travers un proxy, le `http` simple traverse le réseau même vers une adresse de bouclage : un mot de passe ou un jeton Knox y est refusé | aucun |
| `ATLAS_TIMEOUT_SECONDS` | le plus de secondes qu'une requête vers une adresse peut prendre, plus de 0. Une requête n'attend pas non plus au-delà de ce qui reste du budget de son appel. Une requête envoyée sans réponse à temps n'est pas renvoyée à une autre adresse (elle tourne peut-être encore) : l'appel répond `unavailable`, ou `time_budget` quand le budget de l'appel a coupé l'attente | `10` |
| `ATLAS_CONNECT_TIMEOUT_SECONDS` | le plus de secondes pour ouvrir une connexion vers une adresse, plus de 0 et moins qu'`ATLAS_TIMEOUT_SECONDS`, pour qu'une adresse muette laisse la place à la suivante à temps | `2` |
| `ATLAS_MAX_CONCURRENT_REQUESTS` | requêtes vers Atlas en vol dans le processus, tous appels confondus, de 1 à 256 ; c'est aussi le nombre de threads des négociations Kerberos | `16` |
| `ATLAS_MAX_RESPONSE_BYTES` | le plus long corps d'une réponse d'Atlas, une fois décompressé, de 1048576 à 67108864. Lu en flux et arrêté au-delà de la borne : l'appel répond `too_large`. Chaque requête en cours peut en tenir autant, environ 6 fois une fois analysée en JSON | `4194304` |
| `ATLAS_CLUSTERS` | objet JSON qui associe chaque catalogue Trino à son cluster Atlas, comme `{"hive": "primary", "iceberg": "primary"}`. Les catalogues sont mis en minuscules ; un catalogue nommé deux fois une fois mis en minuscules est une erreur de démarrage. Utilisé par `describe_catalog_table` et pour `trino_names` (voir [Les outils](tools.md#describe_catalog_table)) | aucun : aucun nom Trino n'est résolu |
| `ATLAS_TABLE_TYPES` | les types d'entité d'une table, séparés par des virgules, dans l'ordre où `describe_catalog_table` les essaie | `hive_table,iceberg_table` |
| `ATLAS_CATALOG_TABLE_TYPES` | objet JSON qui donne à des catalogues Trino les types d'`ATLAS_TABLE_TYPES` qu'ont leurs tables, comme `{"hive": ["hive_table"], "iceberg": ["iceberg_table"]}`. À définir quand plusieurs catalogues lisent un même cluster : `trino_names` nomme alors chaque table sous les catalogues qui peuvent la lire. Un catalogue hors d'`ATLAS_CLUSTERS`, ou un type hors d'`ATLAS_TABLE_TYPES`, est une erreur de démarrage | tous les types pour chaque catalogue |

Les règles de chaque mode d'identité, vérifiées au démarrage :

| Mode | Accepte | Refuse |
|---|---|---|
| `jwt` | les réglages `ATLAS_TOKEN_EXCHANGE_*` ci-dessous | `ATLAS_AUTH`, tout réglage de compte (`ATLAS_USER`, `ATLAS_PASSWORD*`, `ATLAS_KNOX_TOKEN*`, `ATLAS_PRINCIPAL`, `ATLAS_KEYTAB`, `ATLAS_SPN`), et toute adresse `http` vers un autre hôte |
| `impersonation` | `ATLAS_AUTH=kerberos`, `ATLAS_PRINCIPAL`, `ATLAS_KEYTAB`, `ATLAS_IMPERSONATION_CHECK_USER` (un utilisateur que la règle d'utilisateur proxy autorise, autre que le principal : le serveur ne démarre que si Atlas sert `admin/session` avec `doAs=<lui>` à son nom), éventuellement `ATLAS_SPN` | un autre `ATLAS_AUTH`, un utilisateur, un mot de passe ou un jeton, et toute adresse `http` vers un autre hôte |
| `service` | un compte : `ATLAS_USER` et `ATLAS_PASSWORD` (ou son fichier), `ATLAS_KNOX_TOKEN` (ou son fichier), ou `ATLAS_AUTH=kerberos` avec son principal et son keytab | aucun compte, un compte à moitié donné (un utilisateur sans mot de passe), un mot de passe ou un jeton Knox en `http` vers un autre hôte. Kerberos en `http` démarre, avec un avertissement |

Le `http` vers une adresse de boucle locale (`localhost`, `127.0.0.0/8`, `::1`) ne quitte jamais
l'hôte et est traité comme du `https` : un sidecar, un port redirigé, un Atlas local.

## Échange de jetons

Le mode `jwt` seulement. Le serveur est un client OAuth du fournisseur d'identité : il présente le
jeton vérifié de l'appelant et demande un jeton dont l'audience est Atlas (Knox).

| Variable | Rôle | Défaut |
|---|---|---|
| `ATLAS_TOKEN_EXCHANGE_URL` | le point de jeton du fournisseur d'identité ; `https` seulement, puisqu'il porte un secret client | aucun (obligatoire en `jwt`) |
| `ATLAS_TOKEN_EXCHANGE_CLIENT_ID` | le client confidentiel de ce serveur chez le fournisseur d'identité, envoyé en authentification Basic | aucun (obligatoire en `jwt`) |
| `ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET`, `ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET_FILE` | son secret, ou le chemin d'un fichier qui le contient (relu quand le fichier change, comme un secret monté ; la dernière valeur est gardée tant qu'il ne peut pas être lu). `--check` dit qu'il est défini, jamais ce qu'il est | aucun (obligatoire en `jwt`) |
| `ATLAS_TOKEN_EXCHANGE_AUDIENCE` | l'audience du jeton demandé pour Atlas, celle que Knox accepte. Jamais une audience que ce serveur accepte : un recoupement est une erreur de démarrage | aucun (obligatoire en `jwt`) |
| `ATLAS_TOKEN_EXCHANGE_SCOPE` | les scopes à demander avec ce jeton, séparés par des espaces | aucun |
| `ATLAS_TOKEN_EXCHANGE_VERIFY` | vérification TLS du point de jeton : `true`, `false`, ou le chemin d'un fichier d'autorités. Une valeur comme `1`, `0`, `yes` ou `no` est une erreur de démarrage ; `false` fait l'objet d'un avertissement | `true` |
| `ATLAS_TOKEN_EXCHANGE_TIMEOUT_SECONDS` | le plus de secondes qu'un échange peut prendre en tout, plus de 0. Les appels qui arrivent ensemble avec le même jeton partagent un seul échange | `10` |

Un jeton échangé est gardé en mémoire, indexé par une empreinte du jeton de l'appelant, jusqu'à
30 secondes avant son expiration, pour 1024 appelants au plus.

## Identité

| Variable | Rôle | Défaut |
|---|---|---|
| `MCP_AUTH_ENABLED` | vérifier les jetons porteurs des appelants | `true` |
| `MCP_AUTH_REQUIRED` | refuser en `401` une requête sans jeton valide. `true` avec `MCP_AUTH_ENABLED=false` est une erreur de démarrage | `true` |
| `MCP_JWKS_URL` | le point JWKS du fournisseur d'identité ; le `http` simple fait l'objet d'un avertissement | aucun (obligatoire quand l'authentification est active) |
| `MCP_OIDC_ISSUER` | l'émetteur qu'un jeton doit porter (`iss`) | aucun (obligatoire quand l'authentification est active) |
| `MCP_OIDC_AUDIENCE` | l'audience qu'un jeton doit porter : celle que le fournisseur d'identité donne aux jetons émis pour ce serveur (RFC 8707) ; jamais celle d'Atlas | aucun (celle-ci ou `MCP_RESOURCE_URL` est obligatoire quand l'authentification est active) |
| `MCP_RESOURCE_URL` | l'URL canonique de ce serveur, comme `https://mcp.example.com/mcp`. Elle est acceptée comme audience, et nommée dans les métadonnées de ressource protégée que le serveur publie alors (RFC 9728) et dans le défi d'un `401` | aucun |
| `MCP_JWT_LEEWAY_SECONDS` | tolérance sur `exp`, `nbf` et `iat` pour l'écart d'horloge entre l'émetteur et ce serveur, de 0 à 300 | `30` |
| `MCP_JWKS_TIMEOUT_SECONDS` | le plus de secondes qu'une lecture du JWKS peut prendre en tout, plus de 0 | `5` |
| `MCP_JWKS_CACHE_SECONDS` | combien de temps les clés lues dans le JWKS sont gardées, au moins `MCP_JWKS_MIN_REFRESH_SECONDS` | `300` |
| `MCP_JWKS_MIN_REFRESH_SECONDS` | l'intervalle le plus court entre deux lectures du JWKS, une lecture échouée comprise, 1 ou plus | `30` |
| `MCP_JWT_ALGORITHMS` | les algorithmes de signature qu'un jeton peut utiliser, séparés par des virgules, parmi `RS256`, `RS384`, `RS512`, `PS256`, `PS384`, `PS512`, `ES256`, `ES384` et `ES512`. Un algorithme à secret partagé (comme `HS256`) ou `none` est une erreur de démarrage | `RS256` |
| `MCP_JWT_USER_CLAIM` | la claim qui nomme l'utilisateur, tel qu'Atlas et Ranger le connaissent. Keycloak met un identifiant opaque dans `sub` : nommez `preferred_username` (ou la claim que remplit votre annuaire). Un jeton sans la claim est refusé ; aucune autre claim n'est essayée. En `impersonation`, la valeur doit aussi correspondre à `[A-Za-z0-9._@-]` (1 à 256 caractères) | `sub` |
| `MCP_JWT_CLIENT_CLAIMS` | les claims qui nomment l'application à laquelle un jeton a été émis, séparées par des virgules, dans l'ordre : la première que porte le jeton l'emporte | `azp,client_id` |
| `MCP_JWT_SCOPE_CLAIMS` | les claims qui portent les scopes d'un jeton, séparées par des virgules, dans l'ordre ; une chaîne séparée par des espaces ou une liste de chaînes | `scope` |
| `MCP_ALLOWED_HOSTS` | filtre de l'en-tête Host (la protection contre le DNS rebinding du SDK) : entrées `hôte` ou `hôte:port`, séparées par des virgules, `hôte:*` pour tout port. Une fois le filtre actif, une requête qui porte un en-tête `Origin` est refusée (403). Vide, tout Host est servi | aucun (désactivé) |

[Identité](identity.md#vérification-des-jetons) dit quelles combinaisons empêchent le serveur de
démarrer.

## Outils exposés

| Variable | Rôle | Défaut |
|---|---|---|
| `MCP_TOOLSETS` | groupes d'outils intégrés, séparés par des virgules : `search`, `entity`, `lineage`, `glossary`, `types`, `relationship`, `admin` (voir [Les outils](tools.md#vue-densemble)). Avec une valeur vide, aucun groupe | non défini : tous les groupes sauf `relationship`, dix-huit outils |
| `MCP_TOOLS` | outils intégrés ajoutés aux groupes, séparés par des virgules | aucun |
| `MCP_EXCLUDE_TOOLS` | outils retirés, séparés par des virgules, ceux d'un plugin ou d'une extension compris ; l'emporte sur les deux autres | aucun |
| `MCP_READ_ONLY` | gardé pour les outils d'écriture d'une version ultérieure : cette version n'en a aucun, et `false` est une erreur de démarrage | `true` |

Un outil retiré n'est pas enregistré : il est absent de `tools/list`, et un appel à cet outil est
refusé comme un appel à un outil inconnu. Un nom qui n'est ni un groupe ni un outil empêche le
démarrage, tout comme un choix qui ne laisse aucun outil. Les instructions envoyées aux hôtes
MCP disent à un agent comment lire le catalogue en peu d'appels, avec les seuls outils exposés ;
quand un des outils du choix par défaut n'est pas exposé, elles listent ceux qui le sont.

## Bornes des outils

| Variable | Rôle | Défaut |
|---|---|---|
| `MCP_SEARCH_LIMIT` | entités d'une page de `search_entities` et de `search_dsl`, glossaires d'une page de `list_glossaries`, quand l'agent donne `limit` 0 ; de 1 à `MCP_SEARCH_MAX_LIMIT` | `25` |
| `MCP_SEARCH_MAX_LIMIT` | le plus grand `limit` qu'un agent peut demander, de 1 à 1000 | `100` |
| `MCP_SEARCH_MAX_OFFSET` | le plus grand `offset`, de 0 à 1000000000 : un agent en boucle ne parcourt pas tout le catalogue | `10000` |
| `MCP_QUERY_MAX_CHARS` | le plus long texte d'une recherche basique (`query` de `search_entities`), de 16 à 100000 caractères | `500` |
| `MCP_DSL_MAX_CHARS` | la plus longue requête DSL de `search_dsl`, de 16 à 100000 caractères | `2000` |
| `MCP_LINEAGE_DEPTH` | la profondeur de `get_lineage` quand l'agent donne `depth` 0, de 1 à `MCP_LINEAGE_MAX_DEPTH` | `3` |
| `MCP_LINEAGE_MAX_DEPTH` | la plus grande profondeur qu'un agent peut demander, de 1 à 20 | `6` |
| `MCP_LINEAGE_MAX_ENTITIES` | les entités qu'une réponse de lignage garde, de 1 à 100000 ; les autres sont comptées dans `entities_cut` | `200` |
| `MCP_MAX_RELATIONS` | les objets qu'une liste d'une réponse garde (les colonnes d'une table, les termes d'un glossaire, les entités auxquelles un terme est affecté...), de 1 à 100000 ; les autres sont comptés dans `<liste>_cut` | `200` |
| `MCP_AUDIT_EVENTS` | les événements de `get_entity_audit` quand l'agent donne `count` 0, de 1 à `MCP_AUDIT_EVENTS_MAX` | `25` |
| `MCP_AUDIT_EVENTS_MAX` | le plus grand `count` qu'un agent peut demander, de 1 à 1000 | `100` |
| `MCP_TEXT_CHARS` | les caractères qu'un texte du catalogue garde (une description, une définition), de 1 à 1000000, une fois nettoyé ; un champ coupé est nommé dans `cut` | `2000` |
| `MCP_MAX_RESULT_BYTES` | le plus d'octets JSON d'une réponse, de 4096 à 67108864. Au-delà, les listes perdent des éléments par la fin, chacune comptée dans `<liste>_cut`, puis les longs textes sont coupés et les plus gros champs écartés, et `truncated` avec `truncated_reason` `bytes` le disent ; une réponse qui ne peut pas tenir est une erreur `too_large` | `262144` |

## Appels simultanés, limites de débit et temps

Chaque appel d'outil passe par la même porte : les limites de débit d'abord, puis une place parmi
les appels simultanés, puis le budget de l'appel. Un appel que la porte refuse n'exécute rien :
l'agent reçoit une erreur d'outil MCP (`isError: true`) dont le texte est
`{"error", "kind", "hint", "retry_after_seconds"}`, `kind` valant `busy` ou `rate_limited`,
et l'audit écrit une ligne `refused`. `retry_after_seconds` est le délai avant qu'un appel de
plus passe pour `rate_limited`, et une courte pause fixe, 2 s, pour `busy` (une place se libère
quand un appel en cours finit, ce que nul ne sait à l'avance) : un agent attend au moins ce
délai, ajoute un aléa, et attend plus longtemps au deuxième refus. Les limites sont tenues dans la mémoire de chaque
processus : lisez [Sécurité](security.md#limites-de-débit) pour ce que cela signifie avec
plusieurs répliques.

| Variable | Rôle | Défaut |
|---|---|---|
| `MCP_CALL_TIMEOUT_SECONDS` | budget de temps d'un appel d'outil, toutes les requêtes Atlas et l'échange de jetons de l'appel compris, compté depuis l'arrivée de l'appel. Au-delà, aucune requête ne démarre, celles en vol sont annulées et l'agent reçoit une erreur `time_budget`. `0` ne fixe aucun budget, et fait l'objet d'un avertissement | `60` |
| `MCP_MAX_CONCURRENT_CALLS` | appels d'outils qu'un processus exécute à la fois, de 1 à 1024. Au-delà, un appel est refusé `busy` aussitôt, jamais mis en file | `32` |
| `MCP_MAX_CONCURRENT_CALLS_PER_CALLER` | combien de ces appels un appelant peut exécuter à la fois, jusqu'à 1024, `0` pour aucune limite propre. Au-delà, seul cet appelant est refusé `busy`, et l'audit dit `caller_busy`. La valeur par défaut empêche un agent qui lance ses appels en parallèle de prendre toutes les places du pod | `4` |
| `MCP_RATE_LIMIT_CALLER_PER_MINUTE` | appels par minute pour chaque appelant, `0` pour aucune limite. L'appelant est le sujet vérifié ; sans lui, en mode `service`, chaque appel compte pour le compte de service, et sinon pour un appelant partagé | `600` |
| `MCP_RATE_LIMIT_CALLER_BURST` | appels qu'un appelant peut faire d'un coup avant que le débit s'applique, de 1 à 1000000 | `60` |
| `MCP_RATE_LIMIT_CLIENT_PER_MINUTE` | appels par minute pour chaque application cliente, quel que soit son utilisateur, `0` pour aucune limite. L'application est le `client_id` vérifié du jeton (`MCP_JWT_CLIENT_CLAIMS`) | `0` |
| `MCP_RATE_LIMIT_CLIENT_BURST` | appels qu'une application peut faire d'un coup avant que le débit s'applique, de 1 à 1000000 | `600` |

## Service

| Variable | Rôle | Défaut |
|---|---|---|
| `MCP_TRANSPORT` | `streamable-http`, `sse` ou `stdio` | `streamable-http` |
| `MCP_PORT`, `MCP_HEALTH_PORT` | ports d'écoute, transports HTTP seulement ; le serveur écoute sur toutes les interfaces | `3000`, `3001` |
| `MCP_SERVER_NAME` | nom annoncé aux hôtes | `atlas-mcp` |
| `MCP_USER_TOKEN` | stdio seulement : le jeton d'accès de l'utilisateur, vérifié comme un en-tête porteur ; en mode `jwt`, c'est aussi le jeton échangé pour Atlas | aucun (obligatoire en stdio quand `MCP_AUTH_REQUIRED=true`) |
| `MCP_STATELESS_HTTP` | `streamable-http` seulement : `true` sert chaque requête seule, sans session, si bien que toute réplique répond à tout client ; `false` garde une session par client dans le processus, et un client d'une révision 2025 a alors besoin d'une affinité vers une réplique | `true` |
| `MCP_READY_TIMEOUT_SECONDS` | le plus de secondes que `/ready` attend Atlas, plus de 0 ; au-delà, `/ready` répond `atlas_timeout` | `3` |
| `MCP_READY_CACHE_SECONDS` | combien de temps une réponse en échec de `/ready` est gardée, 0 ou plus. `0` sonde à chaque requête | `5` |
| `MCP_READY_KEEP_SECONDS` | combien de temps une réponse `ready` est gardée, quand c'est plus long que `MCP_READY_CACHE_SECONDS`. Une requête à laquelle Atlas a répondu pour un outil entre-temps vaut une sonde | `60` |
| `MCP_SHUTDOWN_DELAY_SECONDS` | transports HTTP : sur SIGTERM, secondes pendant lesquelles le serveur continue de servir, chaque réponse fermant sa connexion, pour que le répartiteur de charge et les clients passent aux autres répliques | `5` |
| `MCP_SHUTDOWN_TIMEOUT_SECONDS` | transports HTTP : ensuite, secondes laissées aux appels en cours pour finir avant que le serveur annule leurs requêtes Atlas et s'arrête | `MCP_CALL_TIMEOUT_SECONDS`, sinon `120` |
| `MCP_REQUEST_HEADER_SECONDS` | transports HTTP, les deux ports : secondes laissées à une connexion pour envoyer une requête complète (ses en-têtes), 0 ou plus. `0` ne fixe aucune limite | `30` |
| `MCP_REQUEST_BODY_SECONDS` | transports HTTP : secondes laissées à une requête pour envoyer tout son corps, 0 ou plus. Au-delà, la requête reçoit `408`. `0` ne fixe aucune limite. La taille d'un corps est bornée aussi (voir [Sécurité](security.md#les-requêtes-qui-ne-finissent-jamais)) | `30` |

## Audit et journaux

| Variable | Rôle | Défaut |
|---|---|---|
| `MCP_AUDIT_MAX_NAMES` | les GUID que la liste `entities` de la ligne d'audit d'un appel garde, de 1 à 100000. Les autres sont comptés dans `entities_cut`, jamais écrits | `200` |
| `MCP_AUDIT_REFUSALS_PER_MINUTE` | les lignes `refused` d'une même raison et d'un même appelant vérifié écrites par minute. Au-delà, une ligne compte les autres (`repeated`). `0` les écrit toutes | `600` |
| `MCP_AUDIT_REQUIRED` | `true` : aucun appel d'outil ne s'exécute tant que la ligne d'audit ne peut pas être écrite, et une réponse ne part qu'une fois sa ligne écrite ; l'agent reçoit `audit_unavailable`, et `/ready` répond 503. `false` : les appels sont servis, et les lignes attendent de la place | `false` |
| `MCP_LOG_FORMAT` | `text` (`NIVEAU:logger:message`) ou `json` (un objet JSON par ligne, les champs de l'audit au premier niveau) | `text` |
| `MCP_LOG_LEVEL` | le niveau du journal technique : `DEBUG`, `INFO`, `WARNING` ou `ERROR`. L'audit est écrit à tous les niveaux | `INFO` |
| `MCP_SDK_LOG_LEVEL` | le niveau des loggers du SDK MCP (`mcp.*`, l'audit excepté). En `INFO` ils écrivent les identifiants de session, en `DEBUG` les requêtes, arguments compris : ne l'augmentez que pour un diagnostic | `WARNING` |
| `MCP_OTEL` | `on` envoie les spans OpenTelemetry du serveur lui-même, un par requête, à l'exportateur que fixent les variables standard `OTEL_*` ; il demande l'extra `otel`, sinon le serveur refuse de démarrer. `off` n'en envoie aucun, et retire les spans du SDK MCP (voir [Exploitation](operations.md#opentelemetry)) | `off` |
| `MCP_TRUSTED_PROXIES` | les proxys devant le serveur, CIDR ou adresses séparés par des virgules : l'audit lit l'adresse du client dans leur `X-Forwarded-For`, depuis la droite, l'en-tête `traceparent` qu'ils posent relie la ligne d'un appel à leur trace, et le `X-Request-Id` qu'ils posent devient le `request_id` de la ligne (de tout autre pair, le serveur génère le sien). Une entrée illisible empêche le démarrage | aucun : l'adresse du pair |

## Plugins et extensions

| Variable | Rôle | Défaut |
|---|---|---|
| `MCP_TOOL_PLUGINS` | noms, séparés par des virgules, de fonctions d'enregistrement installées sous le groupe de points d'entrée `akko_mcp_atlas.tools` | aucun |
| `MCP_EXTENSIONS` | noms, séparés par des virgules, d'extensions installées sous le groupe de points d'entrée `akko_mcp_atlas.extensions` | aucun |

Un nom inconnu empêche le démarrage. [Développeurs](developers.md) dit ce que chacun peut ajouter.

## Environnement que le serveur ne possède pas

| Variable | Effet |
|---|---|
| `OTEL_*` | avec `MCP_OTEL=on`, les variables standard d'OpenTelemetry fixent l'exportateur et l'échantillonnage |
| `OTEL_PYTHON_TRACER_PROVIDER` | quand elle nomme un fournisseur qu'aucun paquet installé ne fournit, le serveur la retire au démarrage, le dit, et n'émet aucun span |
| `HTTP_PROXY`, `HTTPS_PROXY`, `NO_PROXY` | jamais lues pour Atlas, ni pour `/ready` (`ATLAS_PROXY` l'est) ; les lectures du JWKS et l'échange de jetons passent par elles, comme le font les clients HTTP Python habituels, pour qu'un proxy d'entreprise atteigne le fournisseur d'identité |
