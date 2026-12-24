# Déploiement

[English](../en/deployment.md) · **Français**

## Installer

```bash
pip install akko-mcp-atlas                 # ou : pipx install akko-mcp-atlas
pip install 'akko-mcp-atlas[kerberos]'     # ATLAS_AUTH=kerberos : impersonation, ou un compte de service Kerberos
uvx akko-mcp-atlas --version               # le lancer sans l'installer, comme le font la plupart des hôtes MCP
```

L'extra `kerberos` construit `pyspnego` avec ses liaisons Kerberos, qui demandent les en-têtes de
MIT Kerberos (`libkrb5-dev` sur Debian, `krb5-devel` sur Red Hat). L'extra `otel` ajoute le SDK
OpenTelemetry pour `MCP_OTEL=on`. Vous pouvez aussi installer depuis les sources :

```bash
git clone https://github.com/AKKO-p/akko-mcp-atlas.git
cd akko-mcp-atlas
python -m venv .venv && source .venv/bin/activate
pip install -e .
```

Le paquet installe un module Python (`akko_mcp_atlas`) et une commande (`akko-mcp-atlas`).
`python -m akko_mcp_atlas` lance le même point d'entrée. Python 3.12 ou 3.13 est requis.

## Lancer

Indiquez au serveur Atlas et votre fournisseur d'identité, puis démarrez-le. Les défauts sont les
plus sûrs : chaque requête s'exécute sous l'appelant (`jwt`), et le serveur refuse une requête
sans jeton valide.

```bash
export ATLAS_URL=https://knox.example.com:8443/gateway/default/atlas
export ATLAS_CLUSTERS='{"hive": "primary", "iceberg": "primary"}'   # facultatif : catalogues Trino vers clusters Atlas

# Vérification des jetons : jetons émis pour ce serveur, vérifiés avec le JWKS du fournisseur
export MCP_JWKS_URL=https://idp.example.com/realms/data/protocol/openid-connect/certs
export MCP_OIDC_ISSUER=https://idp.example.com/realms/data
export MCP_OIDC_AUDIENCE=akko-mcp-atlas      # l'audience que le fournisseur donne aux jetons de ce serveur
export MCP_RESOURCE_URL=https://mcp-atlas.example.com/mcp   # facultatif : l'URL canonique de ce serveur
export MCP_JWT_USER_CLAIM=preferred_username # Keycloak ; le défaut est sub

# Un jeton pour Knox, par échange de jetons (RFC 8693), jamais celui de l'appelant
export ATLAS_TOKEN_EXCHANGE_URL=https://idp.example.com/realms/data/protocol/openid-connect/token
export ATLAS_TOKEN_EXCHANGE_CLIENT_ID=akko-mcp-atlas
read -rs ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET && export ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET
export ATLAS_TOKEN_EXCHANGE_AUDIENCE=knox

akko-mcp-atlas --check
akko-mcp-atlas
```

`read -rs` lit le secret client sans l'afficher, il reste donc hors de l'historique du shell.
[Identité](identity.md) couvre les autres modes d'identité. `--check` affiche la configuration
effective (jamais un secret) et tout avertissement, et sort avec le statut 2 si un réglage
empêcherait le serveur de démarrer ; `--check --strict` demande aussi à Atlas s'il est prêt. Une
fois démarré, le serveur journalise :

```text
INFO:akko_mcp_atlas.__main__:serving transport=streamable-http port=3000 auth=True strict=True identity=jwt extensions=none
```

Vérifiez qu'il est vivant et qu'il joint Atlas :

```bash
curl -s localhost:3001/health   # {"status":"ok"}       ne touche jamais Atlas
curl -s localhost:3001/ready    # {"status":"ready"}    GET /api/atlas/admin/status, puis admin/version
curl -s localhost:3001/metrics  # exposition Prometheus
```

Quand Atlas ne répond pas, `/ready` renvoie `503` avec `{"status": "error", "reason": ...}`, un
code court comme `atlas_unreachable` ou `atlas_tls_failed`, jamais l'erreur elle-même, qui va au
journal du serveur ([Santé et métriques](operations.md#santé-et-métriques) liste les codes).

## Transports

`streamable-http` (`/mcp`) est le défaut, et ce qu'attendent les hôtes actuels. Réglez
`MCP_TRANSPORT=sse` pour les hôtes plus anciens (`/sse`) ; la vérification des jetons est la même
sur les deux. Avec `MCP_TRANSPORT=stdio`, l'hôte démarre lui-même le serveur, pour un utilisateur :
le jeton est `MCP_USER_TOKEN`, vérifié au démarrage comme un en-tête porteur et, en mode `jwt`,
échangé pour Atlas. Un jeton absent ou invalide empêche le démarrage quand
`MCP_AUTH_REQUIRED=true`. Une entrée pour un hôte comme Claude Desktop :

```json
{
  "mcpServers": {
    "atlas": {
      "command": "uvx",
      "args": ["akko-mcp-atlas"],
      "env": {
        "MCP_TRANSPORT": "stdio",
        "ATLAS_URL": "https://knox.example.com:8443/gateway/default/atlas",
        "MCP_JWKS_URL": "https://idp.example.com/realms/data/protocol/openid-connect/certs",
        "MCP_OIDC_ISSUER": "https://idp.example.com/realms/data",
        "MCP_OIDC_AUDIENCE": "akko-mcp-atlas",
        "MCP_JWT_USER_CLAIM": "preferred_username",
        "MCP_USER_TOKEN": "<le jeton d'accès de l'utilisateur>",
        "ATLAS_TOKEN_EXCHANGE_URL": "https://idp.example.com/realms/data/protocol/openid-connect/token",
        "ATLAS_TOKEN_EXCHANGE_CLIENT_ID": "akko-mcp-atlas",
        "ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET": "<le secret client>",
        "ATLAS_TOKEN_EXCHANGE_AUDIENCE": "knox"
      }
    }
  }
}
```

En HTTP, un hôte joint `http://<serveur>:3000/mcp` et envoie le jeton d'accès de l'utilisateur en
`Authorization: Bearer <jeton>`.

## À côté d'akko-mcp-trino

[akko-mcp-trino](https://github.com/AKKO-p/akko-mcp-trino) lit les données ; ce serveur lit ce que
le catalogue en dit. Les deux prennent les mêmes noms Trino : donnez à ce serveur l'association
des catalogues Trino aux clusters Atlas, et `describe_catalog_table` lit `hive.finance.payments` comme
`finance.payments@primary`, tandis que chaque entité de table qu'il répond porte ses `trino_names` :

```bash
export ATLAS_CLUSTERS='{"hive": "primary", "iceberg": "primary"}'
export ATLAS_TABLE_TYPES=hive_table,iceberg_table
```

Connectez un agent aux deux serveurs. Avec le même fournisseur d'identité et la même claim
d'utilisateur, le même utilisateur est vu par Trino et par Atlas, et Ranger applique ses
politiques aux deux. akko-mcp-trino a aussi son propre fournisseur de contexte Atlas, qui ajoute
des descriptions à ses propres réponses ; ce serveur donne plutôt à l'agent le catalogue entier :
recherche, lignage, glossaire, types.

## Conteneur

Le dépôt fournit deux Dockerfiles : [`Dockerfile`](../../Dockerfile), sur Debian slim, qui
s'exécute sous l'utilisateur non root `mcp` (uid 10001), et [`Dockerfile.ubi9`](../../Dockerfile.ubi9),
sur Red Hat UBI 9. Les deux portent l'extra `kerberos` et les bibliothèques MIT Kerberos, une
vérification de santé sur `/health` et des étiquettes OCI, et installent chaque dépendance depuis
le verrou `requirements/image.txt`, à des versions exactes et avec leurs empreintes (voir
[CONTRIBUTING.fr.md](../../CONTRIBUTING.fr.md)). Les images publiées par chaque version sont
signées ([Sécurité](security.md#vérifier-une-version)).

```bash
docker build -t akko-mcp-atlas:0.2.0 .
read -rs ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET && export ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET
docker run -d --name akko-mcp-atlas -p 3000:3000 -p 3001:3001 \
  -e ATLAS_URL=https://knox.example.com:8443/gateway/default/atlas \
  -e MCP_JWKS_URL=https://idp.example.com/realms/data/protocol/openid-connect/certs \
  -e MCP_OIDC_ISSUER=https://idp.example.com/realms/data \
  -e MCP_OIDC_AUDIENCE=akko-mcp-atlas -e MCP_JWT_USER_CLAIM=preferred_username \
  -e ATLAS_TOKEN_EXCHANGE_URL=https://idp.example.com/realms/data/protocol/openid-connect/token \
  -e ATLAS_TOKEN_EXCHANGE_CLIENT_ID=akko-mcp-atlas -e ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET \
  -e ATLAS_TOKEN_EXCHANGE_AUDIENCE=knox \
  akko-mcp-atlas:0.2.0
```

Un `-e` sans valeur transmet la variable de votre shell : aucun secret n'est tapé sur la ligne de
commande. Pour `impersonation`, montez le keytab en lecture seule et nommez-le :

```bash
docker run -d --name akko-mcp-atlas -p 3000:3000 -p 3001:3001 \
  -v /etc/security/keytabs/mcp-atlas.keytab:/keytabs/mcp-atlas.keytab:ro \
  -v /etc/krb5.conf:/etc/krb5.conf:ro \
  -e ATLAS_IDENTITY_MODE=impersonation -e ATLAS_AUTH=kerberos \
  -e ATLAS_PRINCIPAL=mcp-atlas/mcp.example.com@EXAMPLE.COM \
  -e ATLAS_KEYTAB=/keytabs/mcp-atlas.keytab \
  -e ATLAS_URL=https://atlas.example.com:21443 \
  -e MCP_JWKS_URL=https://idp.example.com/realms/data/protocol/openid-connect/certs \
  -e MCP_OIDC_ISSUER=https://idp.example.com/realms/data \
  -e MCP_OIDC_AUDIENCE=akko-mcp-atlas -e MCP_JWT_USER_CLAIM=preferred_username \
  akko-mcp-atlas:0.2.0
```

`--check` fonctionne aussi dans un conteneur :

```bash
docker run --rm -e ATLAS_URL=... -e MCP_JWKS_URL=... akko-mcp-atlas:0.2.0 akko-mcp-atlas --check
```

Le système de fichiers racine de l'image peut être en lecture seule : le serveur n'écrit rien sur
le disque.

## Kubernetes et OpenShift

Le chart Helm est dans [`charts/akko-mcp-atlas`](../../charts/akko-mcp-atlas/) ; son README liste
ses valeurs. Quelle que soit la plateforme :

- dirigez la sonde de vivacité vers `/health` et la sonde de disponibilité vers `/ready`, sur le
  port de santé ; gardez `MCP_READY_TIMEOUT_SECONDS` sous le délai de la sonde ;
- gardez les secrets (le secret client de l'échange de jetons, un mot de passe, un jeton Knox, un
  keytab) dans des secrets Kubernetes, montés en fichiers : `ATLAS_PASSWORD_FILE` et
  `ATLAS_KNOX_TOKEN_FILE` sont relus quand le secret tourne ;
- réglez `MCP_TRUSTED_PROXIES` sur les adresses du contrôleur d'ingress ou du routeur, pour que
  l'audit nomme le client ;
- réglez `terminationGracePeriodSeconds` au-dessus de `MCP_SHUTDOWN_DELAY_SECONDS` plus
  `MCP_SHUTDOWN_TIMEOUT_SECONDS`
  ([Exploitation](operations.md#plusieurs-instances-et-un-arrêt-propre)) ;
- ne laissez que l'ingress joindre le port MCP, et que Prometheus et le kubelet joindre le port de
  santé ;
- sur OpenShift, l'image UBI 9 s'exécute sous un uid arbitraire du groupe 0 ; l'utilisateur de
  l'image Debian est numérique (10001), si bien que `runAsNonRoot` tient sans `runAsUser`.

### Mémoire

Un pod a besoin d'environ 150 Mio, plus, au pic, `ATLAS_MAX_CONCURRENT_REQUESTS` réponses de
`ATLAS_MAX_RESPONSE_BYTES` tenues à la fois, chacune environ 6 fois sa taille une fois analysée en
JSON :

    mémoire ≈ 150 Mio + ATLAS_MAX_CONCURRENT_REQUESTS × ATLAS_MAX_RESPONSE_BYTES × 6
            ≈ 150 Mio + 16 × 4 Mio × 6 ≈ 550 Mio avec les valeurs par défaut

La limite par défaut du chart est 1Gi (demande 256Mi) ; ses valeurs de production demandent
576Mi, pour qu'un nœud ne manque jamais de mémoire au pic, et font tourner deux à six répliques
derrière un budget de perturbation. Relevez la limite avec l'un ou l'autre réglage. Avec
`networkPolicy.enabled`, la sortie vers Atlas prend ses ports dans `atlas.urls` (443 ou 80
quand une adresse n'en nomme pas) ; voir le README du chart.

## Première version

Ce qu'une première version demande une fois, hors du dépôt :

- **Les paquets GHCR sont privés à leur premier envoi.** Après la première version, ouvrez les
  paquets du propriétaire du dépôt et rendez publics l'image (`akko-mcp-atlas`) et le chart
  (`charts/akko-mcp-atlas`), sans quoi personne ne peut les tirer sans jeton.
- **Docker Hub.** L'image par défaut du chart est `akkoai/akko-mcp-atlas` sur Docker Hub. La
  publication ne l'y pousse que si la variable de dépôt `DOCKERHUB_USERNAME` et le secret
  `DOCKERHUB_TOKEN` sont définis ; sans eux l'image va sur GHCR seulement, et l'image par défaut
  du chart n'existe pas (réglez alors `image.repository` sur l'image GHCR).
- **PyPI.** Ajoutez un éditeur de confiance (trusted publisher) pour le projet sur pypi.org (ce
  dépôt, `release.yml`, environnement `pypi`) et définissez la variable de dépôt
  `PYPI_TRUSTED_PUBLISHING=true` ; d'ici là la publication n'envoie rien sur PyPI. Le workflow
  `registry`, qui inscrit la version dans le registre MCP, a besoin de la version sur PyPI.
- **OpenSSF Scorecard.** Ses résultats ne sont publiés que pour un dépôt public ; sur un dépôt
  privé le workflow Scorecard échoue à l'étape de publication.

## Essayer en local

Le dossier [`integration/`](../../integration/) démarre Keycloak et un Atlas ensemble avec Docker
Compose ; le [démarrage rapide](quickstart.md) va de là à une première question. Pour lire un
Atlas local sans fournisseur d'identité, le mode `service` avec un compte Basic en `http` de
boucle locale suffit, pour un essai seulement :

```bash
export ATLAS_URL=http://localhost:21000
export ATLAS_IDENTITY_MODE=service
export ATLAS_USER=admin
export ATLAS_PASSWORD=admin
export MCP_AUTH_ENABLED=false
export MCP_AUTH_REQUIRED=false
akko-mcp-atlas --check
```
