# Audit

[English](../en/audit.md) · **Français**

## Ce que contient la piste

Le serveur écrit une ligne JSON sur le logger `mcp.audit`, sur stderr, pour chacun de ces
événements :

| `event` | Quand |
|---|---|
| `tool_call` | chaque appel d'outil, ceux d'un plugin compris, quelle qu'en soit l'issue |
| `refused` | chaque requête refusée avant qu'un outil s'exécute : à la porte (pas de jeton, un jeton refusé, un hôte, un corps ou une session que refuse le transport), par les limites du serveur (`busy`, `rate_limited`), et un appel d'outil auquel le SDK MCP a répondu lui-même (`unknown_tool`, `invalid_arguments`) |
| `server_start` | une fois, quand le processus s'apprête à servir, `seq` 0 |
| `server_stop` | une fois, quand il s'arrête, de quelque façon qu'il s'arrête |

La ligne suit la version 2 du format d'audit commun aux serveurs MCP d'AKKO (`audit_version`).
Elle dit qui a appelé quel outil, d'où, sous quel utilisateur Atlas, quelles entités ont été
servies et avec quelle issue. Elle ne contient jamais le jeton porteur, une claim d'un jeton non
vérifié, le texte d'une recherche ou d'une requête DSL, les arguments d'un outil ou une valeur
lue : un journal d'audit qui fuit ne doit pas devenir un identifiant ou une question qui fuit.
[`docs/audit-schema-v2.json`](../audit-schema-v2.json) est le schéma JSON d'une ligne.

## Un appel d'outil

En voici un, au format `json`, en mode `jwt`, réparti sur plusieurs lignes pour la lecture (le
serveur l'écrit sur une seule) :

```json
{
  "ts": "2026-12-16T09:41:07.512Z",
  "level": "INFO",
  "logger": "mcp.audit",
  "event": "tool_call",
  "request_id": "7f3a2c19e0b84d6a9c1e5b2f8d4a6c03",
  "tool": "describe_catalog_table",
  "subject": "alice",
  "client_id": "reporting-agent",
  "mcp_client": "claude-code/2.1.0",
  "client_ip": "198.51.100.7",
  "identity_mode": "jwt",
  "atlas_user": "alice",
  "ok": true,
  "error": "",
  "duration_ms": 184,
  "protocol_version": "2025-11-25",
  "rpc_id": "4",
  "mcp_session": "",
  "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736",
  "parent_span_id": "00f067aa0ba902b7",
  "trace_origin": "client",
  "token_id": "jti-0001",
  "query_sha256": "",
  "entities": ["3f6c1a52-8e0b-4b8e-9d2a-5c7e2f1b9a10"],
  "rows": 1,
  "truncated": false,
  "audit_version": 2,
  "instance": "3c9e1f7a2b64",
  "seq": 6,
  "transport": "streamable-http"
}
```

| Champ | Sens |
|---|---|
| `ts`, `event` | quand la ligne a été écrite (la fin de l'appel, UTC, ISO 8601 à la milliseconde), et `tool_call` |
| `request_id` | le `X-Request-Id` envoyé par le proxy ou la passerelle devant le serveur, quand ce pair figure dans `MCP_TRUSTED_PROXIES` et que l'identifiant est simple (lettres, chiffres, `.`, `_`, `:`, `-`, 128 caractères au plus), ou un que le serveur a généré (un client qui n'est pas un proxy de confiance ne le choisit jamais) ; chaque réponse du point MCP le renvoie, et chaque requête que l'appel envoie à Atlas le porte en `X-Request-Id`. Un appel en stdio reçoit le sien |
| `tool` | l'outil appelé |
| `subject` | l'appelant vérifié, d'après `MCP_JWT_USER_CLAIM` ; vide quand aucun jeton n'a été vérifié |
| `client_id` | l'application à laquelle le jeton a été émis, la première des `MCP_JWT_CLIENT_CLAIMS` que porte le jeton ; vérifié avec le jeton, vide sans lui |
| `mcp_client` | `nom/version` du client MCP tel qu'il s'est déclaré (`clientInfo`), coupés à 64 et 32 caractères, ASCII imprimable seulement. Déclaré, jamais vérifié. Vide pour un client de la révision 2025-11-25 servi sans session (`MCP_STATELESS_HTTP=true`, le défaut), qui ne se déclare qu'à son initialisation |
| `client_ip` | l'adresse du client : celle du pair, ou derrière `MCP_TRUSTED_PROXIES`, celle que donne leur `X-Forwarded-For` ([Exploitation](operations.md#ladresse-du-client)) ; vide en stdio |
| `identity_mode` | `ATLAS_IDENTITY_MODE` |
| `atlas_user` | l'utilisateur au nom duquel le serveur a demandé à Atlas de servir les requêtes de l'appel : en `impersonation`, l'appelant, envoyé en `doAs` ; en `jwt`, le `subject` de l'appelant, dont le jeton a été échangé (Atlas ou Knox prennent l'utilisateur dans le jeton échangé, que le serveur ne lit pas : le même utilisateur quand le fournisseur d'identité garde la revendication que lit Knox égale à `MCP_JWT_USER_CLAIM`) ; en `service`, `ATLAS_USER`, le principal Kerberos, ou `knox-token` pour un jeton Knox. Vide quand l'appel n'a envoyé aucune requête (un argument refusé d'abord) |
| `ok`, `error` | l'issue ; `error` est un code, jamais un message : le code d'erreur d'Atlas quand il en a donné un (`ATLAS-404-00-005`), la classe de toute autre erreur (`AtlasUnavailable`, `PermissionError`, `ValueError`, `CallTimeout` au-delà du budget de l'appel), `cancelled` quand le client a cessé d'attendre, le code qu'un plugin nomme avec `note(error=...)`, sinon `tool_error` |
| `duration_ms` | la durée de l'appel |
| `protocol_version` | la révision MCP de la requête, telle que le client l'a déclarée, 16 caractères au plus |
| `rpc_id` | l'id JSON-RPC de la requête `tools/call`, tel que le client l'a envoyé, 64 caractères au plus. Déclaré, jamais vérifié |
| `mcp_session` | les 16 premiers chiffres hexadécimaux du SHA-256 de l'id de session MCP, jamais l'id ; vide en stdio et sans session |
| `trace_id`, `parent_span_id`, `trace_origin` | la trace W3C à laquelle appartient l'appel, quand la requête portait un contexte valide : depuis le `traceparent` du `_meta` de la requête (`client`), ou depuis l'en-tête `traceparent` qu'a posé un proxy de confiance (`edge`) ; vides sinon. Le serveur n'en invente aucune. `tracestate` et `baggage` ne sont jamais lus |
| `token_id` | le `jti` du jeton, jamais le jeton |
| `query_sha256` | le SHA-256 de la requête envoyée pour l'appelant, en hexadécimal : pour `search_dsl`, le texte DSL ; pour `search_entities`, les paramètres de la recherche en lignes `clé=valeur` jointes par un saut de ligne, dans l'ordre `limit`, `offset`, `excludeDeletedEntities`, puis `query`, `typeName`, `classification` quand ils sont donnés (comme `limit=10\noffset=0\nexcludeDeletedEntities=True\nquery=payments`), ou la requête DSL que le serveur écrit quand `term`, `database`, `owner`, `label`, `modified_after` ou `missing` est donné ; pour `describe_catalog_table`, le nom Trino `catalogue.schéma.table` en minuscules ; pour `get_entity_by_name`, le nom du type et le nom qualifié joints par un saut de ligne. Vide pour les autres outils. Hachez le même texte pour trouver les appels qui l'ont demandé |
| `entities` | les GUID de ce que l'appel a demandé et servi : le GUID qu'un agent a donné, noté avant qu'Atlas ne soit interrogé (pour qu'une lecture refusée ou en échec nomme encore sa cible), puis les entités d'une recherche ou d'un lignage, l'entité lue, les glossaires listés, le glossaire, le terme ou la relation lus. Jusqu'à `MCP_AUDIT_MAX_NAMES` ; au-delà, `entities_cut` dit combien il y en avait de plus |
| `rows` | les éléments renvoyés (entités, événements, classifications, types...) ; `null` quand l'appel n'en a renvoyé aucun |
| `truncated`, `truncated_reason` | si la réponse a été coupée, et pourquoi : `limit` (une page ou une borne de l'outil) ou `bytes` (`MCP_MAX_RESULT_BYTES`) ; la raison n'apparaît que lorsqu'elle l'a été |
| `atlas_requests` | les requêtes envoyées à Atlas pour l'appel, toutes les adresses essayées et toutes les redirections comprises ; seulement quand l'appel en a envoyé une |
| `audit_version` | `2` |
| `instance`, `seq` | 12 chiffres hexadécimaux tirés au démarrage du processus, et le rang de la ligne dans ce processus, depuis 1, chaque ligne d'audit comptée, refus compris. Un trou dans `seq` au sein d'une même `instance` est une ligne perdue entre le serveur et le stockage |
| `transport` | `stdio`, `streamable-http` ou `sse` |
| `server` | `akko-mcp-atlas`, sur chaque ligne de la piste : un stockage qui garde les pistes de plusieurs serveurs MCP les distingue par lui |
| `line_cut` | seulement sur une ligne coupée à sa borne, voir ci-dessous |

Chaque liste garde `MCP_AUDIT_MAX_NAMES` noms (200 par défaut) et compte les autres. Une ligne
sérialisée ne dépasse jamais 15000 octets, sous les 16 Kio auxquels les runtimes de conteneurs
coupent une ligne : au-delà, les GUID d'`entities` sont retirés par la fin et comptés dans
`entities_cut`, et `line_cut` vaut `true` ; une valeur n'est jamais coupée en deux. Un champ
qu'ajoute une extension ne prend jamais la place d'un champ du cœur : il est retiré et compté dans
`extra_dropped`.

## Une requête refusée

Chaque requête refusée avant qu'un outil s'exécute écrit une ligne, avec `"event":"refused"`, et
compte dans `mcp_atlas_request_refusals_total{reason}`. Un exemple, une requête sans jeton :

```json
{"ts":"2026-12-16T09:41:08.547Z","level":"INFO","logger":"mcp.audit","event":"refused","request_id":"b81e4d07a2c94f5e8d3a1c6b9e0f2a47","reason":"missing_token","status":401,"client_ip":"198.51.100.7","subject":"","client_id":"","audit_version":2,"instance":"3c9e1f7a2b64","seq":7,"transport":"streamable-http","server":"akko-mcp-atlas"}
```

| Champ | Sens |
|---|---|
| `reason` | pourquoi, un code stable du tableau ci-dessous |
| `status` | le statut HTTP de la réponse ; `0` en stdio, et pour un appel d'outil refusé par les limites du serveur, auquel il est répondu dans MCP |
| `tool` | seulement pour un appel d'outil refusé avant de s'exécuter : l'outil demandé, tel que le client l'a écrit (ASCII imprimable, 128 caractères au plus) |
| `mcp_client`, `identity_mode`, `protocol_version`, `rpc_id`, `mcp_session`, `trace_id`, `parent_span_id`, `trace_origin`, `token_id` | seulement pour un appel d'outil refusé avant de s'exécuter, comme sur une ligne `tool_call` : un refus se relie à la trace et à l'id JSON-RPC du client comme un appel exécuté. En HTTP streamable sans session (`MCP_STATELESS_HTTP=true`, le défaut), `mcp_session` est vide sur ces lignes aussi, et `mcp_client` l'est pour un client de la révision 2025-11-25, qui ne se déclare qu'à son initialisation : un tel refus se relie à son client par `request_id`, `rpc_id`, `trace_id` et `token_id`, jamais par la session |
| `subject`, `client_id` | ceux d'un jeton qui a été vérifié (un refus après le jeton) ; vides sinon. Un jeton que le serveur n'a pas pu vérifier ne nomme personne |
| `repeated`, `since`, `client_ips`, `client_ips_cut` | seulement sur la ligne qui compte les refus non écrits un à un (ci-dessous) |

| Raison | Statut | Quand |
|---|---|---|
| `missing_token` | 401 | pas de jeton porteur, avec `MCP_AUTH_REQUIRED=true` |
| `invalid_token` | 401 | un jeton porteur qui ne se lit pas comme un JWT, ou tout autre échec de la vérification |
| `bad_signature` | 401 | la signature ne correspond pas à la clé |
| `unknown_key` | 401 | aucune clé du JWKS ne correspond au `kid` du jeton |
| `jwks_unreachable` | 401 | la dernière lecture du JWKS a échoué, et le serveur ne détient aucune clé pour le `kid` du jeton |
| `wrong_algorithm` | 401 | un algorithme hors de `MCP_JWT_ALGORITHMS` |
| `wrong_audience` | 401 | aucune audience qu'accepte ce serveur, ou l'audience demandée pour Atlas |
| `wrong_issuer` | 401 | un autre émetteur que `MCP_OIDC_ISSUER` |
| `token_expired`, `token_not_yet_valid` | 401 | après `exp`, ou avant `nbf` ou `iat`, au-delà de `MCP_JWT_LEEWAY_SECONDS` |
| `missing_claim` | 401 | pas d'`exp`, d'`iss` ou d'`aud` |
| `no_user_claim` | 401 | pas de `MCP_JWT_USER_CLAIM` utilisable |
| la raison d'une extension | le sien | un mot court en minuscules ; toute autre est écrite et comptée comme `extension_refused` |
| `host_not_allowed` | 421 | un `Host` hors de `MCP_ALLOWED_HOSTS` |
| `origin_not_allowed` | 403 | un en-tête `Origin` alors que `MCP_ALLOWED_HOSTS` est défini |
| `payload_too_large` | 413 | un corps plus grand que tout appel qu'accepte ce serveur |
| `request_body_timeout` | 408 | un corps non reçu entier en `MCP_REQUEST_BODY_SECONDS` |
| `session_invalid` | 404 | une session MCP que le serveur ne connaît pas, ou qu'un autre appelant a ouverte |
| `not_found` | 404 | un chemin que le serveur ne sert pas |
| `bad_request`, `method_not_allowed`, `not_acceptable`, `unsupported_media_type`, `conflict` | 400, 405, 406, 415, 409 | ce que refuse le transport MCP |
| `transport_refused` | tout autre | tout autre statut par lequel le transport refuse |
| `busy` | 0 | un appel d'outil au-delà de `MCP_MAX_CONCURRENT_CALLS` |
| `caller_busy` | 0 | un appel d'outil au-delà de `MCP_MAX_CONCURRENT_CALLS_PER_CALLER` |
| `rate_limited` | 0 | un appel d'outil au-delà du débit de l'appelant ou de l'application |
| `audit_unavailable` | 0 | un appel d'outil alors que l'audit ne peut pas être écrit, avec `MCP_AUDIT_REQUIRED=true` |
| `unknown_tool` | 0 | un appel d'outil pour un nom que ce serveur ne sert pas (un outil écarté par `MCP_TOOLS` ou `MCP_EXCLUDE_TOOLS` compris) |
| `invalid_arguments` | 0 | un appel d'outil dont le schéma d'entrée de l'outil refuse les arguments (un argument manquant ou mal typé) ; le SDK MCP y répond, aucun outil ne s'exécute |
| `cancelled` | 0 | un appel d'outil que le client a annulé avant que son outil s'exécute |

Une connexion fermée après `MCP_REQUEST_HEADER_SECONDS` sans requête complète est comptée
(`request_header_timeout`) mais n'écrit aucune ligne : aucune requête n'a été faite.

Une raison et un appelant vérifié écrivent au plus `MCP_AUDIT_REFUSALS_PER_MINUTE` (600) lignes par
minute ; les requêtes sans appelant vérifié comptent ensemble. Les autres de cette minute sont
comptées dans une ligne `refused`, écrite à sa fin ou à l'arrêt : `repeated` dit combien, `since`
depuis quand, `client_ips` les 20 premières adresses et `client_ips_cut` combien d'autres. Elle
tient pour plusieurs requêtes : elle ne nomme ni `tool`, ni `rpc_id`, ni session, ni trace. Un refus
compté ne prend aucun `seq`. La métrique les compte tous.

Un outil qui échoue (Atlas a refusé l'appelant, l'outil a refusé la valeur d'un argument, Atlas
est indisponible) est un `tool_call` avec `"ok": false`, pas un refus ; des arguments que refuse
le schéma d'entrée n'atteignent jamais l'outil, et sont `invalid_arguments`. Les requêtes au port de santé ne sont pas
auditées.

## Le démarrage et l'arrêt du serveur

Chaque processus ouvre son audit par une ligne `server_start`, `seq` 0, et le ferme par une ligne
`server_stop` :

```json
{"ts":"2026-12-16T09:30:02.114Z","level":"INFO","logger":"mcp.audit","event":"server_start","version":"0.1.0","build":"","python":"3.12.16","mcp_sdk":"2.3.0","atlas_client":"0.28.1","identity_mode":"jwt","auth_required":true,"audit_required":false,"trusted_proxies":0,"extensions":[],"tools":["search_entities","search_dsl","get_catalog_overview","get_entity","get_entities","get_entity_by_name","list_catalog_tables","describe_catalog_table","describe_catalog_tables","get_entity_classifications","get_entity_audit","get_lineage","list_glossaries","get_glossary","get_term","list_types","get_type","get_server_info"],"limits":{"max_result_bytes":262144,"search_max_limit":100,"lineage_max_depth":6,"call_timeout_s":60.0,"max_concurrent_calls":32,"rate_limit_caller":600,"rate_limit_client":0},"atlas":{"addresses":2,"https":true,"auth":"none","tls_verify":"ca","trino_catalogs":["hive","iceberg"],"table_types":["hive_table","iceberg_table"],"max_response_bytes":4194304},"otel":"off","config_sha256":"4d1f0b9a7c2e3856d0a4f1b7e9c25a3d6b8f0e1c4a7d9b2e5f3c6a0d8b1e4f72","audit_version":2,"instance":"3c9e1f7a2b64","seq":0,"transport":"streamable-http","server":"akko-mcp-atlas"}
{"ts":"2026-12-16T10:20:41.903Z","level":"INFO","logger":"mcp.audit","event":"server_stop","reason":"signal","uptime_s":3039.789,"calls":42,"last_seq":57,"audit_version":2,"instance":"3c9e1f7a2b64","seq":58,"transport":"streamable-http","server":"akko-mcp-atlas"}
```

| Champ | Sens |
|---|---|
| `version`, `build` | la version du paquet, et le commit depuis lequel l'image a été construite ; `build` est vide hors d'une image construite avec `BUILD_COMMIT` |
| `python`, `mcp_sdk`, `atlas_client` | les versions de Python, du SDK MCP et de httpx, le client HTTP qui lit Atlas |
| `identity_mode`, `auth_required`, `audit_required`, `trusted_proxies` | le mode d'identité, si un jeton est exigé, si l'audit l'est (`MCP_AUDIT_REQUIRED`), combien de réseaux liste `MCP_TRUSTED_PROXIES` |
| `extensions`, `tools` | les extensions chargées, les outils exposés (ceux d'un plugin compris) |
| `limits` | `max_result_bytes`, `search_max_limit`, `lineage_max_depth`, `call_timeout_s`, `max_concurrent_calls`, les deux débits par minute |
| `atlas` | comment Atlas est lu, sans adresse ni secret : `addresses` (combien), `https` (si toutes le sont), `auth` (`none` en `jwt`, `kerberos`, `basic` ou `knox`), `tls_verify` (`system` ou `ca`), `trino_catalogs`, `table_types`, `max_response_bytes` |
| `otel` | `off` ou `on` (`MCP_OTEL`) |
| `config_sha256` | le SHA-256 d'une forme canonique de chaque réglage du serveur (`MCP_*`, et ceux de l'échange de jetons), triés par nom, où chaque secret (`MCP_USER_TOKEN`, le secret client de l'échange de jetons) ne vaut que `set` ou `unset` : changer un secret le laisse tel quel, changer une limite le change. Elle couvre aussi la connexion à Atlas : ses adresses (`ATLAS_URL`), `ATLAS_CLUSTERS`, le SHA-256 du fichier d'`ATLAS_CA_BUNDLE` et ses autres réglages, le mot de passe ou le jeton et `ATLAS_PROXY` ne valant que `set` ou `unset`. Un serveur pointé vers un autre Atlas, ou qui fait confiance à une autre autorité, a une autre empreinte |
| `reason` | pourquoi le serveur s'est arrêté : `signal` (SIGTERM, Ctrl+C), `stdin_closed` (l'hôte a fermé stdio), `error` (un démarrage qui a échoué, comme un port déjà pris, ou une exception) |
| `uptime_s`, `calls`, `last_seq` | secondes depuis le démarrage, appels d'outils répondus, `seq` de la ligne précédant l'arrêt |

Un processus tué net (SIGKILL, mémoire épuisée) n'écrit aucun `server_stop` : un `server_start`
sans le sien est un processus qui ne s'est pas terminé de lui-même.

## Relier un appel à Atlas et à Ranger

La ligne d'audit nomme l'utilisateur au nom duquel Atlas a été sollicité (`atlas_user`), l'heure,
combien de requêtes l'appel a envoyées (`atlas_requests`) et les GUID servis. Chacune de ces
requêtes porte le `request_id` de la ligne en `X-Request-Id`. Atlas et Ranger n'enregistrent pas
cet en-tête ; un proxy devant Atlas qui le journalise (un ingress, un maillage de services, une
passerelle d'API) relie par lui son journal d'accès à la ligne. Atlas et
Ranger tiennent leurs propres pistes :

- **L'audit Ranger du service Atlas** enregistre chaque décision d'accès avec l'utilisateur, la
  ressource (le type d'entité, la classification ou le GUID) et l'heure. En `jwt` et
  `impersonation`, son utilisateur est l'appelant, `atlas_user` ; joignez sur l'utilisateur et
  une fenêtre de temps autour de `ts` moins `duration_ms`.
- **L'audit des entités d'Atlas** (`get_entity_audit`) enregistre les changements, pas les
  lectures : ce serveur n'en fait aucun.
- **L'audit de Knox**, en mode `jwt`, enregistre chaque requête passée par sa topologie avec
  l'utilisateur que nommait le jeton.

Atlas, Ranger et Knox voient l'adresse du serveur (celle du pod, ou de la sortie), jamais celle de
l'appelant : seule la ligne de ce serveur porte `client_ip`. Sans identifiant de requête partagé
dans leurs propres enregistrements, la jointure se fait sur l'utilisateur et une fenêtre de
temps : deux appels d'un même utilisateur dans la même seconde ne se distinguent par `request_id`
que là où un proxy l'a journalisé.

En mode `service`, Atlas et Ranger voient un compte pour tous les appelants : seule la ligne de ce
serveur dit qui a demandé (`subject`, `client_id`, `client_ip`). Gardez-la comme piste de
référence.

## À côté d'akko-mcp-trino

Un agent qui lit le catalogue par ce serveur et les données par akko-mcp-trino laisse deux
pistes. Rangées dans un même stockage, elles se lisent comme une seule, par ces champs :

| akko-mcp-atlas | akko-mcp-trino | Notes |
|---|---|---|
| `server` (`akko-mcp-atlas`) | aucun | distingue les deux pistes dans un même stockage ; les lignes d'akko-mcp-trino n'ont pas ce champ : sélectionnez-les comme les lignes qui ne l'ont pas, ou par la source du journal |
| `ts`, `event`, `request_id`, `tool` | les mêmes | les noms d'outils diffèrent : aucun outil ne porte le même nom sur les deux serveurs (`describe_catalog_table` ici, `describe_table` là-bas) |
| `subject`, `client_id`, `mcp_client`, `client_ip` | les mêmes | le même appelant, quand les deux serveurs vérifient des jetons du même fournisseur d'identité avec le même `MCP_JWT_USER_CLAIM` |
| `identity_mode` | le même | les valeurs n'ont pas le même sens : les modes d'Atlas et ceux de Trino |
| `atlas_user` | `trino_user` | qui le système derrière a vu : en mode `service`, le compte |
| `ok`, `error`, `duration_ms` | les mêmes | `error` porte ici le code d'Atlas, là-bas le nom d'erreur de Trino |
| `protocol_version`, `rpc_id`, `mcp_session`, `token_id` | les mêmes | par serveur : un hôte ouvre une session avec chacun |
| `trace_id`, `parent_span_id`, `trace_origin` | les mêmes | le seul champ qui relie une étape d'un agent sur les deux serveurs |
| `query_sha256` | `sql_sha256` | une empreinte de ce qui a été demandé, jamais comparable entre les deux |
| `entities`, `entities_cut` | `tables`, `tables_cut` | des GUID ici, des noms Trino là-bas ; `trino_names` dans la réponse d'une table fait le lien |
| `rows`, `truncated`, `truncated_reason` | les mêmes | |
| `atlas_requests` | `query_ids` | les requêtes envoyées à Atlas, les requêtes que Trino a exécutées |
| `audit_version`, `instance`, `seq`, `transport` | les mêmes | `seq` numérote les lignes de chaque processus, par serveur |

**La trace les relie.** Rien d'autre ne rattache un appel au catalogue à la requête qui le suit :
deux serveurs, deux sessions, deux identifiants de requête. Un hôte qui envoie un `traceparent`
W3C dans le `_meta` de chaque requête, ou une passerelle qui pose l'en-tête devant les deux
serveurs (inscrite dans `MCP_TRUSTED_PROXIES`), donne aux deux lignes le même `trace_id`. Sans
elle, il ne reste que l'appelant et une fenêtre de temps, qui ne distinguent pas deux étapes d'un
agent de deux agents d'une même personne.

## Envoyer la piste à un SIEM

Le serveur écrit sur stderr et ne garde rien : expédier, conserver et protéger les lignes est le
travail de la plateforme. Dans un pod, le collecteur du cluster les lit ; sélectionnez les lignes
du logger `mcp.audit` (avec `MCP_LOG_FORMAT=json`, `"logger":"mcp.audit"`) et envoyez-les au
SIEM. Alertez sur un trou dans `seq` au sein d'une même `instance`, sur
`mcp_atlas_audit_lines_dropped_total` et sur `mcp_atlas_audit_stalled`
([Exploitation](operations.md#quand-la-sortie-des-journaux-casse)). Là où un appel ne doit jamais
être servi sans sa ligne, réglez `MCP_AUDIT_REQUIRED=true`.

## Conservation et intégrité

Le journal propre d'un pod est tourné par le kubelet et part avec le pod : sans collecteur, il n'y
a pas d'audit durable. Gardez les lignes dans un stockage que les opérateurs du serveur ne peuvent
pas modifier, le temps que demande votre réglementation. `instance` et `seq` permettent au
stockage de prouver qu'aucune ligne ne manque entre un `server_start` et son `server_stop` ;
`config_sha256` dit quelle configuration a servi un appel.
