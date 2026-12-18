# Identité

[English](../en/identity.md) · **Français**

## Comment ça marche

```mermaid
flowchart LR
    Host["Hôte MCP<br/>(Claude, Cursor, VS Code, un agent)"]
    IdP["Fournisseur d'identité<br/>(OIDC, JWKS, échange de jetons)"]
    Server["akko-mcp-atlas"]
    Knox["Knox<br/>(topologie)"]
    Atlas["Apache Atlas"]
    Ranger["Ranger<br/>(politiques Atlas)"]

    Host -- "1. appel d'outil + jeton Bearer<br/>(audience : ce serveur)" --> Server
    Server -. "2. vérifie signature, émetteur,<br/>audience, expiration (JWKS)" .-> IdP
    Server -. "3. l'échange contre un jeton<br/>dont l'audience est Knox (RFC 8693)" .-> IdP
    Server -- "4. GET /api/atlas/v2/..., avec ce jeton" --> Knox
    Knox -- "5. utilisateur vérifié" --> Atlas
    Atlas -- "6. cet utilisateur peut-il lire ceci ?" --> Ranger
    Atlas -- "7. ce que cet utilisateur peut lire" --> Server
    Server -- "8. réponse bornée et nettoyée" --> Host
```

L'hôte appelle un outil avec le jeton d'accès de l'utilisateur. Le serveur vérifie le jeton : sa
signature avec le JWKS du fournisseur d'identité, son émetteur, une audience qui nomme ce serveur,
et son expiration. Il refuse en `401` une requête sans jeton valide, et refuse aussi un jeton émis
pour Atlas. Le serveur valide ensuite les arguments de l'outil et n'envoie à Atlas que des
requêtes `GET`, sous le mode d'identité que nomme `ATLAS_IDENTITY_MODE`. Atlas, et Ranger
derrière lui, décident de ce que cette identité peut lire.

| Mode | Qui Atlas voit | Comment Atlas le sait | Quand l'utiliser |
|---|---|---|---|
| `jwt` (défaut) | l'appelant | un jeton que le serveur a obtenu par échange de jetons (RFC 8693), envoyé en `Authorization: Bearer` ; Knox le vérifie | le fournisseur d'identité prend en charge l'échange de jetons OAuth 2.0 et Knox accepte ses jetons |
| `impersonation` | l'appelant | le principal Kerberos du serveur et son keytab, avec `doAs=<appelant>` sur chaque requête ; Atlas l'autorise comme utilisateur proxy | le fournisseur d'identité ne sait pas échanger de jetons, et le serveur peut détenir un keytab |
| `service` | un compte, le même pour tous les appelants | Basic (`ATLAS_USER`), un jeton Knox, ou Kerberos | seulement quand il est nommé : une identité pour tous, annoncée au démarrage et à chaque hôte |

Dans tous les modes, le jeton de l'appelant n'atteint jamais Atlas : la spécification
d'autorisation MCP interdit de le transmettre (« token passthrough »). En mode `jwt`, le serveur
l'envoie au point de jeton du fournisseur d'identité (`ATLAS_TOKEN_EXCHANGE_URL`), et là
seulement ; les autres modes ne l'envoient nulle part. Le nom de l'appelant vient de son jeton
vérifié (`MCP_JWT_USER_CLAIM`), jamais d'un argument d'outil ni d'un en-tête. Un appel sans
appelant vérifié en `jwt` ou en `impersonation` est refusé avec une erreur de `kind`
`permission` : il s'exécuterait sinon sous le compte du serveur. Le serveur refuse de démarrer
dans ces deux modes quand la vérification des jetons est désactivée.

Quel que soit le mode, le serveur ne garde aucun cookie. Une session Atlas (`ATLASSESSIONID`)
nomme un utilisateur : gardée, elle servirait l'appelant suivant sous l'utilisateur de la
session, quels que soient son jeton ou son `doAs`. Chaque requête s'authentifie donc seule.

## Chaque utilisateur avec ses propres droits (`jwt`, le défaut)

Le jeton de l'appelant est émis pour ce serveur : son audience est `MCP_OIDC_AUDIENCE` (ou
`MCP_RESOURCE_URL`). Le serveur l'échange auprès du fournisseur d'identité contre un jeton dont
l'audience est `ATLAS_TOKEN_EXCHANGE_AUDIENCE`, le garde en mémoire jusqu'à 30 secondes avant son
expiration, et l'envoie à Atlas en `Authorization: Bearer`. Le serveur ne détient aucun compte à
lui pour Atlas : un mot de passe, un jeton Knox ou un keytab est une erreur de démarrage dans ce
mode, tout comme une adresse `http` d'`ATLAS_URL` vers un autre hôte. La vérification des jetons
refuse un jeton dont l'audience est celle demandée pour Atlas, et le serveur refuse de démarrer
avec une configuration qui en accepterait un.

Côté fournisseur d'identité, donnez à ce serveur un client confidentiel autorisé à échanger des
jetons, et rendez-lui accessible l'audience que Knox accepte. Avec Keycloak :

- activez *Standard token exchange* sur le client du serveur ;
- ajoutez au client du serveur un mapper d'audience vers le client Knox (ou Atlas) ;
- sur les clients de vos hôtes MCP, ajoutez le client du serveur à l'audience des jetons qu'ils
  obtiennent (avec un mapper d'audience aussi) ;
- placez le nom d'utilisateur qu'Atlas et Ranger connaissent dans la claim que lit le serveur, et
  dans celle que lit Knox.

Côté Knox, la topologie qui expose Atlas doit accepter un JWT porteur de votre fournisseur
d'identité : son fournisseur de fédération JWT vérifie la signature (avec la clé publique ou le
JWKS du fournisseur), l'émetteur et l'audience que vous demandez, et transmet à Atlas
l'utilisateur qu'il nomme. Sa configuration dépend de votre version de Knox et de
l'outil qui l'administre : vérifiez-la sur votre cluster. Knox 1.3, tel qu'une distribution
Hadoop le livre, ne sait pas prendre un mot de passe et un JWT dans une même topologie (son
fournisseur JWT refuse une requête sans jeton, son fournisseur Basic ne connaît pas les jetons) :
le JWT va à une topologie à lui, à côté de celle qui prend le Basic.
[`integration/knox/`](../../integration/knox/) fait passer le serveur par une telle paire de
topologies, devant un Atlas 2.1 kerbérisé. Sans Knox, ce mode demande un Atlas qui vérifie
lui-même les jetons porteurs.

Le dossier [`integration/`](../../integration/) contient un realm Keycloak et un Atlas, lancés
ensemble. `/ready` sonde Atlas sans identifiants dans ce mode, puisque le serveur n'a pas
d'identité propre (voir [Exploitation](operations.md#santé-et-métriques)).

## La claim de l'utilisateur

Le serveur lit l'utilisateur dans `sub` par défaut (`MCP_JWT_USER_CLAIM`). Keycloak met un UUID
dans `sub`, que les politiques d'Atlas et de Ranger ne connaissent pas : réglez
`MCP_JWT_USER_CLAIM=preferred_username` sur le serveur. Entra ID, Okta et Dex mettent aussi une
valeur opaque dans `sub` ; nommez la claim qui porte l'identifiant que votre annuaire et Ranger
connaissent. Le serveur refuse un jeton sans cette claim et ne se rabat jamais sur une autre. Il
accepte les signatures RS256 par défaut (`MCP_JWT_ALGORITHMS`).

En mode `impersonation`, le nom est envoyé dans `doAs` : il doit correspondre à
`[A-Za-z0-9._@-]`, de 1 à 256 caractères (un `utilisateur@ROYAUME` à la Kerberos compris). Un nom
avec tout autre caractère est refusé avec une erreur de `kind` `permission`, avant tout envoi.

### Derrière Knox : la même claim des deux côtés

En mode `jwt` derrière Knox, deux réglages lisent l'utilisateur dans un jeton, et tous deux
valent `sub` par défaut. Le serveur lit le jeton de l'appelant : c'est le `subject` et
l'`atlas_user` de son audit, la clé de ses limites par appelant. Knox lit le jeton échangé : c'est
l'utilisateur qu'il transmet à Atlas (`doAs`), celui que voient l'audit d'Atlas et Ranger. **Ils
doivent nommer la même claim.**

| Côté | Valeur de la chart | Paramètre | Fournisseur qui met l'identifiant dans `sub` | Keycloak par défaut (UUID dans `sub`) |
|---|---|---|---|---|
| ce serveur | `auth.userClaim` | `MCP_JWT_USER_CLAIM` | vide (défaut `sub`) | `preferred_username` |
| Knox, topologie du JWT | `knox.token.principal.claim` du `JWTProvider` | `knox.token.principal.claim` | `sub` (défaut) | `preferred_username` |

Changer de claim ne demande que ces deux valeurs. Si elles diffèrent, rien ne refuse l'appel et
les deux audits nomment deux utilisateurs différents. Constaté derrière Knox 1.3, avec un
Keycloak par défaut, le serveur sur `sub` et Knox sur `preferred_username` : le serveur inscrit
l'UUID comme `subject` et comme `atlas_user`, alors qu'Atlas sert et inscrit la requête au nom
de `alice_admin`. L'audit du serveur ne dit plus qui Atlas a servi, et les limites par appelant
portent sur une autre identité que les droits.

## Sans échange de jetons (`impersonation`)

Quand le fournisseur d'identité ne sait pas échanger de jetons, le serveur atteint Atlas avec son
propre compte Kerberos, et demande à Atlas de servir chaque requête au nom de l'appelant vérifié :

```bash
export ATLAS_IDENTITY_MODE=impersonation
export ATLAS_AUTH=kerberos
export ATLAS_PRINCIPAL=mcp-atlas/mcp.example.com@EXAMPLE.COM
export ATLAS_KEYTAB=/etc/security/keytabs/mcp-atlas.keytab
export ATLAS_IMPERSONATION_CHECK_USER=mcp-atlas-check
export ATLAS_URL=https://atlas.example.com:21443
```

Chaque requête porte `doAs=<appelant>` dans sa chaîne de requête. Atlas doit autoriser le
principal du serveur à agir comme utilisateur proxy, dans `atlas-application.properties`, avec le nom court auquel le principal
correspond :

```text
atlas.proxyuser.mcp-atlas.hosts=mcp.example.com
atlas.proxyuser.mcp-atlas.users=*
atlas.proxyuser.mcp-atlas.groups=analysts
```

`hosts` est comparé à l'adresse d'où Atlas voit venir la requête, et c'est rarement celle du pod.
Sur Kubernetes ou OpenShift, une requête qui sort du cluster porte en général l'adresse du nœud
où tourne le pod (traduction d'adresse source), ou l'adresse de sortie du cluster quand une IP
de sortie (egress IP) ou une passerelle de sortie est posée ; un proxy ou un Knox entre les deux
montre sa propre adresse. Demandez à l'équipe réseau quelle adresse sort du cluster, ou lisez-la
dans le journal d'accès d'Atlas après une requête, et inscrivez cette adresse (celles de tous les
nœuds sans IP de sortie). Un `doAs` refusé depuis certains pods seulement est un nœud absent de
`hosts`.

Restreignez `hosts` aux adresses d'où le serveur tourne, et `users` ou `groups` aux utilisateurs
au nom desquels les agents peuvent agir. Atlas n'honore `doAs` que sur une requête authentifiée
par Kerberos, d'après son code ; vérifiez sur votre cluster cible qu'une requête sous le principal
du serveur avec `doAs=<un utilisateur>` est servie au nom de cet utilisateur (l'audit d'une entité,
ou celui de Ranger, le nomme), et qu'un `doAs` hors de la règle est refusé.

**Le serveur vérifie que `doAs` atteint Atlas avant de servir.** Donnez à
`ATLAS_IMPERSONATION_CHECK_USER` un utilisateur que la règle d'utilisateur proxy autorise, autre
que le principal (un compte réservé à ce contrôle, sans droit dans Ranger, est le plus sûr). Au
démarrage, et dans `--check --strict`, le serveur demande `GET /api/atlas/admin/session` avec
`doAs=<cet utilisateur>` et lit le `userName` qu'Atlas répond :

- cet utilisateur : le serveur démarre ;
- le compte du serveur, ou tout autre utilisateur : il refuse de démarrer, et dit lequel des deux ;
- un `403` : il refuse de démarrer, et désigne la règle d'utilisateur proxy (`hosts` doit contenir
  l'adresse d'où Atlas voit venir les requêtes : celle du nœud ou de sortie, pas celle du pod) ;
- le KDC refuse le compte du serveur (un keytab sans les clés actuelles du principal, un mauvais
  principal, des horloges décalées) : Atlas n'est pas interrogé ; il refuse de démarrer, et
  désigne `ATLAS_PRINCIPAL`, `ATLAS_KEYTAB` et les horloges ;
- pas de réponse (Atlas redémarre, ou est en panne) : il démarre, mais n'est pas prêt. `/ready`
  répond `atlas_unreachable` tant qu'Atlas ne répond rien du tout, puis `atlas_doas_unchecked`
  tant qu'Atlas répond sans avoir servi le contrôle, et redemande à chaque sonde ; un appel qui agit au nom de son
  appelant est refusé sans être envoyé, et redemande aussi. Dès qu'Atlas a servi le contrôle, le
  serveur sert ; si Atlas le refuse alors, `/ready` reste à `atlas_doas_refused` et le journal
  dit pourquoi.

C'est décisif derrière Knox. Une topologie Knox authentifie le serveur, puis envoie sa propre
requête à Atlas, avec son propre `doAs` ou aucun : Atlas sert alors chaque requête au nom de
l'utilisateur de Knox ou du compte du serveur, jamais de l'appelant, et Ranger accorde à chaque
appelant ce que ce compte peut lire. Un `doAs` que le serveur envoie à Knox n'atteint pas
Atlas : Knox pose le sien, celui de l'utilisateur qu'il a authentifié (l'essai de
[`integration/knox/`](../../integration/knox/) le vérifie). Dans ce mode, pointez `ATLAS_URL`
sur Atlas lui-même, ou passez par Knox en mode `jwt`.

La négociation est SPNEGO, avec `pyspnego` (l'extra `kerberos`, présent dans l'image de
conteneur). Chaque négociation charge le keytab dans un cache à elle en mémoire et demande un
ticket au KDC. Le jeton part avec la première requête, sans attendre le défi d'Atlas : chaque
requête est envoyée une fois, et un `401` à un jeton est un refus. Les négociations tournent dans des threads, au plus
`ATLAS_MAX_CONCURRENT_REQUESTS` à la fois. Un KDC qui ne répond pas est distingué d'un refus. En
`http` simple vers un autre hôte, ce mode refuse de démarrer : n'importe qui sur le chemin
pourrait changer le `doAs` d'une requête que le serveur a authentifiée.

Gardez le keytab comme tout identifiant de service : qui le détient peut agir au nom de tout
utilisateur que la règle d'utilisateur proxy autorise.

## Une identité pour tous les appelants (`service`, seulement s'il est nommé)

```bash
export ATLAS_IDENTITY_MODE=service
export ATLAS_USER=mcp-reader
read -rs ATLAS_PASSWORD && export ATLAS_PASSWORD   # ou ATLAS_PASSWORD_FILE, ATLAS_KNOX_TOKEN, ou ATLAS_AUTH=kerberos
```

`read -rs` lit le mot de passe sans l'afficher, il reste donc hors de l'historique du shell.
Chaque requête s'exécute sous ce compte, quel que soit l'appelant : Atlas, Ranger et l'audit des
entités d'Atlas ne distinguent plus les appelants, et chaque appelant lit ce que le compte peut
lire. L'appelant reste nommé dans la ligne d'audit de ce serveur (`subject`), à côté du compte
qu'Atlas a vu (`atlas_user`). Donnez au compte des droits de lecture seulement, et seulement sur
ce que tout appelant de ce serveur peut lire. Le serveur journalise un avertissement au démarrage,
et `--check` l'affiche :

```text
ATLAS_IDENTITY_MODE=service: every request reads Atlas as the account 'mcp-reader', whoever calls; Atlas and Ranger cannot tell callers apart
```

Chaque hôte le reçoit aussi, dans les `instructions` de l'initialisation MCP, sans le nom du
compte. Un hôte, et le modèle qu'il alimente, doivent savoir qu'un seul compte lit pour tous les
appelants, pas lequel :

```text
ATLAS_IDENTITY_MODE=service: every request reads Atlas as one service account, whoever calls; Atlas and Ranger cannot tell callers apart
```

Dans ce mode, laissez de côté `search_dsl` et `get_entity_audit` sauf si tous les appelants en
ont besoin :

```bash
export MCP_EXCLUDE_TOOLS=search_dsl,get_entity_audit
```

- **`search_dsl`.** Une requête DSL large peut occuper le graphe d'Atlas, et dans ce mode Atlas
  et Ranger ne voient que le compte. Une requête coûteuse, ou une rafale de requêtes, ne peut pas
  être rattachée à un appelant du côté d'Atlas, ni limitée là pour un seul appelant.
- **`get_entity_audit`.** L'audit d'une entité nomme les personnes qui l'ont modifiée, et quand.
  Dans ce mode, chaque appelant le lit pour toutes les entités que le compte peut lire, quoi que
  Ranger accorde à l'appelant.

`search_entities` répond aux mêmes besoins que `search_dsl` pour un agent : un nom, un type, une
classification ou un terme.

Un mot de passe ou un jeton Knox est refusé en `http` simple vers un autre hôte, et en `http`
simple vers tout hôte quand `ATLAS_PROXY` le porte ; Kerberos en
`http` démarre avec un avertissement. La vérification des jetons reste active par défaut. Pour
s'en passer, en local, réglez aussi `MCP_AUTH_ENABLED=false` et `MCP_AUTH_REQUIRED=false` ; les
avertissements le disent alors.

## Vérification des jetons

L'hôte envoie le jeton d'accès de l'utilisateur, émis par le fournisseur d'identité pour ce
serveur. Le serveur le vérifie et nomme l'appelant dans la ligne d'audit. Un hôte qui prend en
charge l'autorisation MCP trouve le fournisseur d'identité grâce aux métadonnées de ressource
protégée que le serveur publie quand `MCP_RESOURCE_URL` est défini.

Le serveur refuse de démarrer :

- si l'authentification est active sans `MCP_JWKS_URL`, sans `MCP_OIDC_ISSUER`, ou sans audience
  propre (`MCP_OIDC_AUDIENCE` ou `MCP_RESOURCE_URL`) : une couche d'authentification qui ne peut
  rien vérifier ne doit pas faire semblant ;
- quand il doit exiger un jeton qu'il ne peut pas vérifier (`MCP_AUTH_REQUIRED=true` avec
  `MCP_AUTH_ENABLED=false`) ;
- en mode `jwt` ou `impersonation` avec `MCP_AUTH_ENABLED=false` ;
- quand une audience qu'il accepte est aussi `ATLAS_TOKEN_EXCHANGE_AUDIENCE`.

Les réglages sont dans [Configuration](configuration.md#identité), et les refus que reçoit un
appelant dans [Exploitation](operations.md#refus).

## Ce qui se passe sur une requête

```mermaid
sequenceDiagram
    participant H as Hôte MCP
    participant G as Middleware (ASGI)
    participant T as Outil
    participant I as Fournisseur d'identité
    participant A as Atlas (via Knox)

    H->>G: POST /mcp  Authorization, X-Request-Id
    G->>G: id de requête : celui du proxy de confiance, ou généré
    G->>G: vérifie le JWT (JWKS, iss, aud = ce serveur, exp) → Principal(sujet)
    alt pas de jeton valide (absent, forgé, expiré, émis pour Atlas)
        G-->>H: 401  X-Reason: unauthenticated, ce qu'il faut envoyer
    end
    G->>T: Principal dans une ContextVar
    T->>T: porte : limites de débit, une place, le budget de l'appel
    T->>T: valide les arguments (GUID, nom de type, longueurs, bornes)
    opt mode jwt, pas de jeton échangé valide en mémoire
        T->>I: échange le jeton de l'appelant (RFC 8693)
        I-->>T: jeton dont l'audience est Knox
    end
    T->>A: GET /api/atlas/v2/...  X-Request-Id (jwt : Bearer ; impersonation : SPNEGO + doAs ; service : le compte)
    A-->>T: JSON, tel que Ranger laisse cet utilisateur le lire
    T->>T: mise en forme, texte nettoyé, borné à MCP_MAX_RESULT_BYTES
    T->>G: ligne d'audit {request_id, tool, subject, atlas_user, entities, ok, ...}
    G-->>H: résultat  X-Request-Id
```
