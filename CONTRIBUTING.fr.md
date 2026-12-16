# Contribuer

[English](CONTRIBUTING.md) · **Français**

Merci d'envisager une contribution. Ce projet est petit à dessein ; le garder petit est une
fonctionnalité.

## Règles de base

- **Les tests d'abord.** Chaque changement vient avec un test qui échoue avant le changement et
  passe après. La couverture doit rester à 100 %, lignes et branches ; `pytest` refuse moins.
- **Le serveur ne décide pas des accès.** Atlas et Ranger le font, pour l'identité que donne le
  mode d'identité. Un changement qui met une politique dans le serveur (listes d'entités
  autorisées, filtres par rôle) sera décliné : cela relève de Ranger.
- **Lecture seule.** Le client Atlas n'envoie que des `GET`. L'écriture viendra dans une version
  ultérieure, dans un groupe d'outils à elle, désactivée par défaut
  ([conception](docs/fr/conception.md#4-seconde-phase--lécriture)).
- **Fermer en cas de doute.** Dans le doute, refusez. Une vérification qui ne peut pas vérifier ne
  doit pas faire semblant.
- **Rien qui fuit.** Aucun jeton, secret, adresse, utilisateur ou texte lu dans Atlas dans une
  ligne de journal, un message d'erreur, l'audit ou `--check`.
- **Le code en anglais.** Le code, les commentaires et les messages de commit sont en anglais. Les
  README, la documentation (`docs/en` et `docs/fr`, page pour page) et ce guide existent en
  anglais et en français et sont mis à jour ensemble.
  [Développeurs](docs/fr/developers.md#contribuer-à-la-documentation) donne les termes qu'emploie
  la documentation.

## Mise en place

```bash
git clone https://github.com/AKKO-p/akko-mcp-atlas.git
cd akko-mcp-atlas
python -m venv .venv && source .venv/bin/activate
pip install --require-hashes -r requirements/build.txt -r requirements/dev.txt   # les outils que lance la CI
pip install --no-deps --no-build-isolation -e .
```

## Avant de pousser

```bash
ruff check akko_mcp_atlas tests && ruff format akko_mcp_atlas tests
mypy akko_mcp_atlas
pytest
```

Les tests n'ont besoin ni d'un Atlas ni d'un KDC : ils utilisent une doublure d'Atlas et un faux
SPNEGO. La configuration d'intégration de [`integration/`](integration/) lance le serveur contre
Keycloak et Atlas.

## Dépendances et verrous

`pyproject.toml` déclare des plages, pour que le serveur s'installe à côté d'autres outils. Tout
le reste s'installe depuis un verrou, à des versions exactes et avec leurs empreintes, écrit par
[pip-compile](https://pip-tools.readthedocs.io/) depuis sa source :

| Verrou | Source | Installé par |
|---|---|---|
| `requirements/image.txt` | `requirements/image.in` : les dépendances que déclare le paquet | les images de conteneur, les vérifications de licences et de vulnérabilités |
| `requirements/build.txt` | `requirements/build.in` : l'interface et le moteur de construction, et Cython pour les sdists de l'extra `kerberos` | l'étape de construction des images, les vérifications |
| `requirements/release.txt` | `requirements/release.in` : les outils de construction et twine | la publication |
| `requirements/dev.txt` | `requirements/dev.in` : les outils que lancent les vérifications | la CI et la mise en place ci-dessus |
| `requirements/kerberos.txt` | `requirements/kerberos.in` : l'extra `kerberos` (`pyspnego[kerberos]`) | les images de conteneur (leur étape de construction construit les wheels), la vérification des licences |

Les versions des outils (pytest, ruff, mypy et les autres) ne vivent que dans
`requirements/dev.txt` : les extras `test` et `dev` de `pyproject.toml` les nomment sans version.
Les wheels sont construits par le moteur verrouillé, sans isolation
(`python -m build --no-isolation`), pour qu'aucun outil de construction ne soit récupéré hors
verrou. Le verrou `kerberos` construit gssapi et krb5 depuis leurs sdists contre le MIT Kerberos
du système (`libkrb5-dev`).

`scripts/lock.sh` est l'unique endroit où la CI et la publication lisent les versions : le Python
des verrous (`LOCK_PYTHON`, lu dans la ligne `FROM` du Dockerfile), les versions de Python des
vérifications (`CHECK_PYTHONS`) et les plateformes de l'image (`IMAGE_PLATFORMS`). Dans
l'environnement mis en place ci-dessus, sur ce Python :

```bash
bash scripts/lock.sh compile    # après un changement d'un fichier .in ou des dépendances de pyproject.toml
bash scripts/lock.sh check      # recompiler, empreintes comprises, échouer si un verrou change
bash scripts/lock.sh verify     # chaque version du verrou de l'image a un wheel pour chaque plateforme
PIP_COMPILE_ARGS="--upgrade-package httpx" bash scripts/lock.sh compile   # un paquet à sa dernière version
```

Le [Dockerfile](Dockerfile) (Debian slim) et [Dockerfile.ubi9](Dockerfile.ubi9) (Red Hat UBI 9)
fixent leurs images de base par condensé et leurs paquets système par version. Le workflow de
publication, dans [`.github/workflows/`](.github/workflows/), construit les images et le chart
Helm ([`charts/akko-mcp-atlas`](charts/akko-mcp-atlas/)) et les signe.

Chaque nuit, [`watch.yml`](.github/workflows/watch.yml) lance l'intégration réelle, audite les
verrous de `main` ([`scripts/audit.sh`](scripts/audit.sh), pip-audit) et analyse les deux images
de la dernière version publiée avec Grype (hautes et critiques, avec correctif). Un échec est
écrit dans un seul ticket ouvert, étiqueté `watch` ; fermez-le une fois le correctif fusionné ou
publié. Pour ignorer une alerte, ajoutez-la à `scripts/audit.sh` avec la raison pour laquelle le
serveur n'est pas exposé et une date de revue. Pour changer de version de Grype, modifiez
ensemble `GRYPE_VERSION` et `GRYPE_SHA256`, d'après la ligne de
`grype_<version>_linux_amd64.tar.gz` dans le `checksums.txt` de cette version.

## Pull requests

1. Forkez, créez une branche depuis `main` (`git checkout -b feat/mon-changement`).
2. Gardez un changement par pull request.
3. Écrivez le message de commit comme un court titre à l'impératif, une ligne vide, puis
   *pourquoi* le changement existe. Les préfixes conventionnels (`feat:`, `fix:`, `docs:`) sont
   bienvenus.
4. Mettez à jour `CHANGELOG.md` sous *Unreleased*.
5. Ouvrez la pull request ; la CI lance le lint, les types, les tests sur chaque version de Python
   de `scripts/lock.sh`, la fraîcheur des verrous, une construction du paquet et une construction
   de l'image.

## Signaler un bogue

Ouvrez un ticket avec la version (`akko-mcp-atlas --version`), les versions d'Atlas et de Knox, le mode d'identité, le transport, le `X-Reason` et l'id de requête en cause,
et la plus petite configuration qui le reproduit (`akko-mcp-atlas --check` l'affiche sans
secrets). Ne collez jamais un jeton, un mot de passe ou un keytab.

## Problèmes de sécurité

N'ouvrez pas de ticket public. Voir [SECURITY.fr.md](SECURITY.fr.md).
