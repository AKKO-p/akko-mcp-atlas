# Contributing

**English** · [Français](CONTRIBUTING.fr.md)

Thank you for considering a contribution. This project is small on purpose; keeping it small is a
feature.

## Ground rules

- **Tests first.** Every change comes with a test that fails before the change and passes after
  it. Coverage must stay at 100 %, lines and branches; `pytest` refuses less.
- **The server does not decide access.** Atlas and Ranger do, for the identity the identity mode
  gives. A change that puts policy in the server (allow lists of entities, filters by role) will
  be declined: that belongs in Ranger.
- **Read-only.** The Atlas client sends `GET` only. Writing comes in a later release, in a group
  of tools of its own, off by default ([design](docs/en/design.md#4-second-phase-writing)).
- **Fail closed.** When in doubt, refuse. A check that cannot verify must not pretend to.
- **Nothing that leaks.** No token, secret, address, user or text read from Atlas in a log line,
  an error message, the audit or `--check`.
- **Code in English.** Code, comments and commit messages are in English. The READMEs, the
  documentation (`docs/en` and `docs/fr`, page for page) and this guide exist in English and
  French and are updated together. [Developers](docs/en/developers.md#contributing-to-the-docs)
  gives the terms the documentation uses.

## Set up

```bash
git clone https://github.com/AKKO-p/akko-mcp-atlas.git
cd akko-mcp-atlas
python -m venv .venv && source .venv/bin/activate
pip install --require-hashes -r requirements/build.txt -r requirements/dev.txt   # the tools CI runs
pip install --no-deps --no-build-isolation -e .
```

## Before you push

```bash
ruff check akko_mcp_atlas tests && ruff format akko_mcp_atlas tests
mypy akko_mcp_atlas
pytest
```

The tests need neither an Atlas nor a KDC: they use a double of Atlas and a fake SPNEGO. The
integration setup in [`integration/`](integration/) runs the server against Keycloak and Atlas.

## Dependencies and locks

`pyproject.toml` declares ranges, so that the server installs next to other tools. Everything
else installs from a lock, at exact versions and with their hashes, written by
[pip-compile](https://pip-tools.readthedocs.io/) from its source:

| Lock | Source | Installed by |
|---|---|---|
| `requirements/image.txt` | `requirements/image.in`: the dependencies the package declares | the container images, the license and vulnerability checks |
| `requirements/build.txt` | `requirements/build.in`: the build frontend and backend, and Cython for the sdists of the `kerberos` extra | the images' build stage, the checks |
| `requirements/release.txt` | `requirements/release.in`: the build tools and twine | the release |
| `requirements/dev.txt` | `requirements/dev.in`: the tools the checks run | CI and the setup above |
| `requirements/kerberos.txt` | `requirements/kerberos.in`: the `kerberos` extra (`pyspnego[kerberos]`) | the container images (their build stage builds the wheels), the license check |

The versions of the tools (pytest, ruff, mypy and the others) live in `requirements/dev.txt`
only: the `test` and `dev` extras of `pyproject.toml` name them without a version. The wheels are
built by the locked backend, without isolation (`python -m build --no-isolation`), so that no
build tool is fetched unlocked. The `kerberos` lock builds gssapi and krb5 from their sdists
against the system's MIT Kerberos (`libkrb5-dev`).

`scripts/lock.sh` is the one place CI and the release read the versions from: the Python of the
locks (`LOCK_PYTHON`, read from the Dockerfile's `FROM` line), the Python versions of the checks
(`CHECK_PYTHONS`) and the platforms of the image (`IMAGE_PLATFORMS`). In the environment set up
above, on that Python:

```bash
bash scripts/lock.sh compile    # after a change to a .in file or to the dependencies of pyproject.toml
bash scripts/lock.sh check      # compile again, hashes included, fail if a lock changes
bash scripts/lock.sh verify     # every pin of the image lock has a wheel for each platform
PIP_COMPILE_ARGS="--upgrade-package httpx" bash scripts/lock.sh compile   # one package to its latest version
```

The [Dockerfile](Dockerfile) (Debian slim) and [Dockerfile.ubi9](Dockerfile.ubi9) (Red Hat UBI 9)
pin their base images by digest and their system packages by version. The release workflow, in
[`.github/workflows/`](.github/workflows/), builds the images and the Helm chart
([`charts/akko-mcp-atlas`](charts/akko-mcp-atlas/)) and signs them.

Every night, [`watch.yml`](.github/workflows/watch.yml) runs the live integration, audits the
locks of `main` ([`scripts/audit.sh`](scripts/audit.sh), pip-audit) and scans the two images of
the latest release with Grype (high and critical, with a fix). A failure is written in one open
issue labelled `watch`; close it once the fix is merged or released. To ignore an advisory, add
it to `scripts/audit.sh` with why the server is not exposed and a review date. To move Grype, set
`GRYPE_VERSION` and `GRYPE_SHA256` together, from the line of
`grype_<version>_linux_amd64.tar.gz` in that release's `checksums.txt`.

## Pull requests

1. Fork, branch from `main` (`git checkout -b feat/my-change`).
2. Keep one change per pull request.
3. Write the commit message as a short imperative title, a blank line, then *why* the change
   exists. Conventional prefixes (`feat:`, `fix:`, `docs:`) are welcome.
4. Update `CHANGELOG.md` under *Unreleased*.
5. Open the pull request; CI runs lint, types, the tests on every Python version of
   `scripts/lock.sh`, the freshness of the locks, a package build and an image build.

## Reporting a bug

Open an issue with the version (`akko-mcp-atlas --version`), the Atlas and Knox versions, the identity mode, the transport, the relevant `X-Reason` and request id, and the
smallest configuration that reproduces it (`akko-mcp-atlas --check` prints it without secrets).
Never paste a token, a password or a keytab.

## Security issues

Do not open a public issue. See [SECURITY.md](SECURITY.md).
