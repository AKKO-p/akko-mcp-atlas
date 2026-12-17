#!/usr/bin/env bash
# Known vulnerabilities in the locks (pip-audit), and the one list of the advisories ignored, each
# with its reason and the date it is reviewed by. Run by CI on every change and by the nightly
# watch (.github/workflows/watch.yml), in an environment installed from requirements/dev.txt.
#
#   bash scripts/audit.sh
set -euo pipefail
cd "$(dirname "$0")/.."

# None today. An entry is an advisory id, with a comment above it: why the server is not exposed,
# and the date it is reviewed by.
ignored=()
args=()
for id in ${ignored[@]+"${ignored[@]}"}; do args+=(--ignore-vuln "$id"); done

pip-audit --disable-pip --require-hashes -r requirements/image.txt -r requirements/build.txt \
  -r requirements/release.txt -r requirements/dev.txt -r requirements/kerberos.txt ${args[@]+"${args[@]}"}
