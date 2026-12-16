# Compatibilité

[English](../en/compatibility.md) · **Français**

## Versions prises en charge

| | Pris en charge |
|---|---|
| Python | 3.12, 3.13 (testé sur les deux) |
| Apache Atlas | 2.1 et 2.3, testés (voir plus bas) ; 2.2 et 2.4 servent la même API REST v2, non testés |
| Apache Knox | facultatif ; pas encore testé contre un Knox réel (voir plus bas) |
| API d'Apache Atlas | REST v2 (`/api/atlas/v2/...`) et `admin/version`, `admin/status` ; `GET` seulement |
| Fournisseurs d'identité | tout fournisseur OIDC qui publie un JWKS ; l'échange de jetons OAuth 2.0 (RFC 8693) pour le mode `jwt` par défaut, comme l'échange de jetons standard de Keycloak |
| Kerberos | MIT Kerberos, par `pyspnego` (l'extra `kerberos`), pour `impersonation` et un compte de service Kerberos |
| MCP | transports `streamable-http`, `sse` et `stdio`, par le SDK officiel `mcp` 2.x |
| Modèles | tous : le serveur ne parle jamais à un modèle |

## Ce qui a été testé, et ce qui ne l'a pas été

Seul ce qui a tourné contre un vrai Atlas est indiqué comme testé. Le reste suit l'API documentée
d'Atlas et de Knox, et reste à vérifier sur votre cluster avant de s'y fier.

| Montage | État |
|---|---|
| mode `service`, Basic, en direct vers Apache Atlas 2.3.0 (conteneur) | testé par l'intégration de nuit (`integration/`) : les quinze outils, `/ready`, l'audit |
| mode `service`, Basic, en direct vers l'Atlas 2.1 de Cloudera CDP 7.1.9 (TLS, port 31443) | testé à la main : les outils, `/ready`, `--check --strict` |
| mode `jwt`, échange de jetons avec Keycloak | l'échange est testé par l'intégration de nuit ; l'intégration n'a pas de Knox, donc Atlas refuse le jeton échangé, comme prévu |
| mode `jwt` derrière une topologie Knox qui accepte un JWT porteur | non testé |
| mode `service` derrière Knox (`cdp-proxy-api`, Basic) | non testé |
| mode `impersonation` (Kerberos et `doAs`) | testé avec des doublures de SPNEGO et d'Atlas seulement ; pas contre un Atlas kerbérisé |
| Apache Atlas 2.2 et 2.4 | non testés |

## Adresses

`ATLAS_URL` est l'adresse de base ; le serveur ajoute `/api/atlas/...`.

| Chemin vers Atlas | `ATLAS_URL` | Notes |
|---|---|---|
| via Knox | `https://<knox>:8443/gateway/<topologie>/atlas` | la topologie Knox qui expose l'API d'Atlas ; le mode `jwt` demande qu'elle accepte un JWT porteur de votre fournisseur d'identité |
| via Knox sur Cloudera CDP | `https://<knox>:8443/gateway/cdp-proxy-api/atlas` | la topologie d'API, qui prend des identifiants Basic (ou un jeton) ; jamais `cdp-proxy`, voir plus bas |
| direct, TLS | `https://<hôte>:21443` | le port TLS par défaut d'Atlas ; prenez celui où écoute votre Atlas |
| direct, TLS, sur Cloudera CDP | `https://<hôte>:31443` | le port TLS d'Atlas sur CDP (31000 sans TLS) |
| direct, simple | `http://<hôte>:21000` | le port par défaut d'Atlas ; accepté pour `service` sans mot de passe ni jeton, pour Kerberos avec un avertissement, et pour tout mode sur une adresse de boucle locale |
| haute disponibilité | deux adresses, séparées par une virgule | la redirection du serveur passif vers l'actif est suivie ; une adresse muette est mise de côté |

**Une topologie Knox pour navigateurs ne sert pas ce serveur.** Une topologie à authentification
unique (sur Cloudera CDP, `cdp-proxy`) répond à une requête sans session de navigateur par une
redirection vers sa page de connexion. Le serveur ne suit jamais une redirection hors
d'`ATLAS_URL` : chaque appel répond `permission` (`atlas redirected outside ATLAS_URL`), et
`/ready` répond `atlas_unavailable`. Faites pointer `ATLAS_URL` sur la topologie faite pour les
clients d'API (sur CDP, `cdp-proxy-api`), et vérifiez qu'elle expose Atlas : une topologie sans
le service `ATLAS` (ou `ATLAS-API`) répond 404 sous `/atlas`. Une vérification rapide depuis le
réseau du serveur, le mot de passe du compte lu à l'invite :

```bash
curl -s -o /dev/null -w '%{http_code}\n' -u "$ATLAS_USER" \
  https://<knox>:8443/gateway/cdp-proxy-api/atlas/api/atlas/admin/version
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

Les schémas des outils contiennent des chaînes, des entiers, des booléens et des énumérations
avec des valeurs par défaut, sans `anyOf` : les modèles qui gèrent mal `anyOf`, dont ceux de
Mistral, les appellent tels qu'écrits. Chaque réponse est du JSON envoyé une fois, en texte, sans
copie structurée, pour que le modèle la lise une fois. Les hôtes qui envoient `clientInfo` sont
nommés dans l'audit (`mcp_client`) ; les hôtes de la révision 2026-07-28 le déclarent dans chaque
requête.

## Ce que 0.1.0 ne fait pas

- Aucune écriture : classifier, affecter des termes et modifier des descriptions sont prévus pour
  une version ultérieure, désactivés par défaut
  ([Conception](conception.md#4-seconde-phase--lécriture)). `MCP_READ_ONLY=false` est refusé.
- Ni l'API v1 d'Atlas, ni les points en masse, ni l'export ou l'import.
- Aucune session avec Atlas : chaque requête s'authentifie seule.
