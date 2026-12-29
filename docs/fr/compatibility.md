# Compatibilité

[English](../en/compatibility.md) · **Français**

## Versions prises en charge

| | Pris en charge |
|---|---|
| Python | 3.12, 3.13 (testé sur les deux) |
| Apache Atlas | 2.1 et 2.3, testés (voir plus bas) ; 2.2 et 2.4 servent la même API REST v2, non testés |
| Apache Knox | facultatif ; testé contre Knox 1.3 tel qu'une distribution Hadoop le livre (voir plus bas) |
| API d'Apache Atlas | REST v2 (`/api/atlas/v2/...`) et `admin/version`, `admin/status`, `admin/metrics` ; `GET` seulement |
| Fournisseurs d'identité | tout fournisseur OIDC qui publie un JWKS ; l'échange de jetons OAuth 2.0 (RFC 8693) pour le mode `jwt` par défaut, comme l'échange de jetons standard de Keycloak |
| Kerberos | MIT Kerberos, par `pyspnego` (l'extra `kerberos`), pour `impersonation` et un compte de service Kerberos |
| MCP | transports `streamable-http`, `sse` et `stdio`, par le SDK officiel `mcp` 2.x |
| Modèles | tous : le serveur ne parle jamais à un modèle |

## Ce qui a été testé, et ce qui ne l'a pas été

Seul ce qui a tourné contre un vrai Atlas est indiqué comme testé. Le reste suit l'API documentée
d'Atlas et de Knox, et reste à vérifier sur votre cluster avant de s'y fier. Les contrôles de
`integration/cluster/` (un Atlas que vous faites tourner) et de `integration/kerberos/` (un Atlas
kerbérisé que l'essai démarre) se rejouent par leur `run.sh`, dont l'en-tête dit quoi lui donner.

| Montage | État |
|---|---|
| mode `service`, Basic, en direct vers Apache Atlas 2.3.0 (conteneur) | testé par l'intégration de nuit (`integration/`) : les dix-huit outils par défaut, `/ready`, l'audit |
| mode `service`, Basic, en direct vers un Atlas 2.1 livré dans une distribution Hadoop (TLS) | testé à la main : les outils, `/ready`, `--check --strict` |
| mode `service`, Basic, vers un Atlas 2.1 en service livré dans une distribution Hadoop (http simple, par un relais en boucle locale) | testé par `integration/cluster/` : les outils, `/ready`, le compte retenu après un `401` et libéré quand son fichier de secret change, les limites par appelant et par pod, l'audit contre son schéma, `X-Request-Id` |
| mode `jwt`, échange de jetons avec Keycloak | l'échange est testé par l'intégration de nuit ; l'intégration n'a pas de Knox, donc Atlas refuse le jeton échangé, comme prévu |
| mode `jwt` derrière une topologie Knox qui accepte un JWT porteur | testé (`integration/knox/`) : Knox 1.3 d'une distribution Hadoop, son fournisseur JWT lisant le JWKS de Keycloak, devant un Atlas 2.1 kerbérisé (SPNEGO et `doAs`) ; un utilisateur lit, un autre est refusé par Atlas, l'audit nomme chacun ; un jeton d'un autre émetteur, sans l'audience ou expiré est refusé ; une mauvaise autorité, Atlas arrêté derrière Knox, chacun avec son code `/ready` |
| mode `service` derrière une topologie Knox pour clients d'API (Basic) | testé (`integration/knox/`), même montage : les outils, un 401 de Knox (`atlas_auth_failed`, compte mis en attente), un 403 d'Atlas, Atlas arrêté (`atlas_unavailable`) |
| mode `impersonation` derrière Knox | sans objet : les topologies d'API de Knox prennent un mot de passe ou un JWT, pas SPNEGO, et Knox remplace le `doAs` qu'un client envoie par le sien (vérifié par `integration/knox/`) ; à utiliser en direct vers Atlas |
| mode `impersonation` (Kerberos et `doAs`), en direct vers un Apache Atlas 2.3.0 kerbérisé et vers un Atlas 2.1 kerbérisé livré dans une distribution Hadoop (conteneurs, boucle locale) | testé par `integration/kerberos/` : `doAs` honoré (chaque appelant servi en son nom), non honoré (aucune règle de proxy, un utilisateur que la règle exclut) et keytab refusé (pas de démarrage), Atlas muet (démarré, pas prêt), Atlas en retard (prêt dès qu'il répond), l'audit |
| la chart sur OpenShift 4.22, SCC `restricted-v2`, image UBI 9 construite dans le projet | testé par `integration/helm/openshift.sh` : le pod tourne, pas en root, `/health` 200, et refus par défaut sans Atlas à joindre (`/ready` 503 `atlas_unreachable`, le port MCP 401 sans jeton) ; pas encore relié à un Atlas sur OpenShift |
| Apache Atlas 2.2 et 2.4 | non testés |

## Adresses

`ATLAS_URL` est l'adresse de base ; le serveur ajoute `/api/atlas/...`.

| Chemin vers Atlas | `ATLAS_URL` | Notes |
|---|---|---|
| via Knox | `https://<knox>:8443/gateway/<topologie>/atlas` | la topologie Knox faite pour les clients d'API, qui prend des identifiants Basic (ou un jeton), jamais une topologie à authentification unique (voir plus bas) ; le mode `jwt` demande qu'elle accepte un JWT porteur de votre fournisseur d'identité |
| direct, TLS | `https://<hôte>:21443` | le port TLS par défaut d'Atlas ; une distribution peut en utiliser un autre : prenez celui où écoute votre Atlas |
| direct, simple | `http://<hôte>:21000` | le port par défaut d'Atlas ; accepté pour `service` sans mot de passe ni jeton, pour Kerberos avec un avertissement, et pour tout mode sur une adresse de boucle locale |
| haute disponibilité | deux adresses, séparées par une virgule | la redirection du serveur passif vers l'actif est suivie ; une adresse muette est mise de côté |

**Une topologie Knox pour navigateurs ne sert pas ce serveur.** Une topologie à authentification
unique répond à une requête sans session de navigateur par une
redirection vers sa page de connexion. Le serveur ne suit jamais une redirection hors
d'`ATLAS_URL` : chaque appel répond `permission` (`atlas redirected outside ATLAS_URL`), et
`/ready` répond `atlas_unavailable`. Faites pointer `ATLAS_URL` sur la topologie faite pour les
clients d'API, et vérifiez qu'elle expose Atlas : une topologie sans
le service `ATLAS` (ou `ATLAS-API`) répond 404 sous `/atlas`. Une vérification rapide depuis le
réseau du serveur, le mot de passe du compte lu à l'invite :

```bash
curl -s -o /dev/null -w '%{http_code}\n' -u "$ATLAS_USER" \
  https://<knox>:8443/gateway/<topologie-api>/atlas/api/atlas/admin/version
# 200 : la topologie expose Atlas et prend le compte ; 401 : le compte ; 302 : une topologie SSO ;
# 404 : la topologie n'expose pas Atlas
```

## Ce que demande chaque mode

| Mode | D'Atlas et de Knox | Du fournisseur d'identité |
|---|---|---|
| `jwt` | un Knox (ou un Atlas) qui vérifie un JWT porteur : sa signature, son émetteur, son audience, et la claim d'utilisateur qu'il lit. Vérifiez le fournisseur JWT de la topologie sur votre version de Knox | l'échange de jetons pour le client confidentiel de ce serveur, avec l'audience qu'accepte Knox |
| `impersonation` | Kerberos sur Atlas, et `atlas.proxyuser.<principal>.hosts`, `.users`, `.groups` dans `atlas-application.properties` pour le principal du serveur. Atlas n'honore `doAs` que sur une requête Kerberos, d'après son code : vérifiez-le sur le cluster cible | des jetons émis pour ce serveur, avec une claim d'utilisateur qui porte l'identifiant qu'Atlas connaît |
| `service` | un compte avec des droits de lecture dans Ranger | des jetons émis pour ce serveur, sauf si l'authentification est désactivée |

## Hôtes MCP et modèles

Les schémas des outils contiennent des chaînes, des entiers, des booléens, des énumérations et
des listes de chaînes, avec des valeurs par défaut, sans `anyOf` : les modèles qui gèrent mal
`anyOf`, dont ceux de Mistral, les appellent tels qu'écrits. Chaque réponse est du JSON envoyé une fois, en texte, sans
copie structurée, pour que le modèle la lise une fois. Les hôtes qui envoient `clientInfo` sont
nommés dans l'audit (`mcp_client`) ; les hôtes de la révision 2026-07-28 le déclarent dans chaque
requête.

## Ce que 0.2.0 ne fait pas

- Aucune écriture : classifier, affecter des termes et modifier des descriptions sont prévus pour
  une version ultérieure, désactivés par défaut
  ([Conception](conception.md#4-seconde-phase--lécriture)). `MCP_READ_ONLY=false` est refusé.
- Ni l'API v1 d'Atlas, ni l'export ou l'import. Le point d'accès en masse des entités est lu
  (`GET`), jamais écrit.
- Aucune session avec Atlas : chaque requête s'authentifie seule.
