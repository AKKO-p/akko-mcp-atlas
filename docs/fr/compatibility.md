# Compatibilité

[English](../en/compatibility.md) · **Français**

## Versions prises en charge

| | Pris en charge |
|---|---|
| Python | 3.12, 3.13 (testé sur les deux) |
| Apache Atlas | 2.1 à 2.4 |
| Apache Knox | facultatif ; pour le mode `jwt`, une topologie qui accepte un JWT porteur |
| API d'Apache Atlas | REST v2 (`/api/atlas/v2/...`) et `admin/version`, `admin/status` ; `GET` seulement |
| Fournisseurs d'identité | tout fournisseur OIDC qui publie un JWKS ; l'échange de jetons OAuth 2.0 (RFC 8693) pour le mode `jwt` par défaut, comme l'échange de jetons standard de Keycloak |
| Kerberos | MIT Kerberos, par `pyspnego` (l'extra `kerberos`), pour `impersonation` et un compte de service Kerberos |
| MCP | transports `streamable-http`, `sse` et `stdio`, par le SDK officiel `mcp` 2.x |
| Modèles | tous : le serveur ne parle jamais à un modèle |

Pendant le développement, le serveur a tourné contre des conteneurs d'Apache Atlas 2.1.0 et
2.3.0. Les points qu'il lit appartiennent tous à l'API REST v2 des versions d'Atlas ci-dessus.

## Adresses

`ATLAS_URL` est l'adresse de base ; le serveur ajoute `/api/atlas/...`.

| Chemin vers Atlas | `ATLAS_URL` | Notes |
|---|---|---|
| via Knox | `https://<knox>:8443/gateway/<topologie>/atlas` | la topologie Knox qui expose Atlas ; le mode `jwt` demande qu'elle accepte un JWT porteur de votre fournisseur d'identité |
| direct, TLS | `https://<hôte>:21443` | le port TLS par défaut d'Atlas ; prenez celui où écoute votre Atlas |
| direct, simple | `http://<hôte>:21000` | le port par défaut d'Atlas ; accepté pour `service` sans mot de passe ni jeton, pour Kerberos avec un avertissement, et pour tout mode sur une adresse de boucle locale |
| haute disponibilité | deux adresses, séparées par une virgule | la redirection du serveur passif vers l'actif est suivie ; une adresse muette est mise de côté |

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
