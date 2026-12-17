#!/usr/bin/env bash
# The checks of akko-mcp-atlas against an Atlas of a cluster, in the service mode: the tools,
# /ready, the account held after a 401 and released when its secret changes, the limits (per
# caller and per pod), the audit line by line against docs/audit-schema-v2.json, X-Request-Id
# (kept only from a trusted proxy, sent to Atlas), and no secret in any log.
#
#   ATLAS_TARGET=10.0.0.5:21000 ATLAS_USER=reader ATLAS_PASSWORD_FILE=/path/to/password \
#     integration/cluster/run.sh
#
# ATLAS_TARGET  host:port of Atlas's plain http port, reachable from a Docker container
# ATLAS_USER    an Atlas account with read rights; ATLAS_PASSWORD_FILE holds its password
#               (copied for the run, never printed)
# EXPECT_ATLAS_VERSION  optional: the prefix the Atlas version must have (2.1, say)
# MCP_IMAGE     an image to test rather than one built from this repository
# IT_SUBNET     the run's network (default 10.231.0.0/24); KEEP=1 leaves everything running
#
# The servers reach Atlas through a relay in their network namespace (compose.yaml), so the
# password only travels in plain http over loopback and the relay's hop. Each run generates
# Keycloak's secrets and a wrong password; it removes its containers, volumes and files.
set -uo pipefail
cd "$(dirname "$0")"
: "${ATLAS_TARGET:?host:port of Atlas}" "${ATLAS_USER:?an Atlas account}"
: "${ATLAS_PASSWORD_FILE:?a file holding the password of the account}"
export COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-akko-mcp-atlas-cluster}"
export MCP_IMAGE="${MCP_IMAGE:-akko-mcp-atlas:integration}"
secret() { head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n'; }
export MCP_CLIENT_SECRET="$(secret)" INTEGRATION_PASSWORD="$(secret)" KEYCLOAK_ADMIN_PASSWORD="$(secret)"
WORK=$(mktemp -d) && export WORK
mkdir -p "$WORK/secret" "$WORK/lock" "$WORK/out"
install -m 0400 "$ATLAS_PASSWORD_FILE" "$WORK/secret/atlas-password"
secret > "$WORK/lock/password"
chmod 0600 "$WORK/lock/password"
# The servers and the check run as uid 10001.
chown -R 10001 "$WORK/secret" "$WORK/lock" "$WORK/out" 2>/dev/null || chmod -R a+rwX "$WORK"
failed=0
cleanup() {
  if [ "${KEEP:-0}" = "1" ]; then echo "KEEP=1: project $COMPOSE_PROJECT_NAME and $WORK left"; return; fi
  docker compose --profile check down -v --remove-orphans >/dev/null 2>&1
  rm -rf "$WORK"
  echo "== project $COMPOSE_PROJECT_NAME removed: $(docker ps -aq --filter "label=com.docker.compose.project=$COMPOSE_PROJECT_NAME" | wc -l | tr -d ' ') containers left"
}
trap cleanup EXIT

if [ "$MCP_IMAGE" = "akko-mcp-atlas:integration" ]; then
  echo "== 0. Build the image from this repository"
  docker build --quiet -t "$MCP_IMAGE" ../.. >/dev/null || exit 1
fi

echo "== 1. Start (project $COMPOSE_PROJECT_NAME, Atlas $ATLAS_TARGET)"
if ! docker compose up -d --wait --wait-timeout 300; then
  docker compose ps -a; docker compose logs --tail 40; exit 1
fi

echo "== 2. Checks"
docker compose --profile check run --rm --no-deps check run || failed=1

echo "== 3. The logs, the audit, the requests that reached Atlas"
for s in mcp-service mcp-limits mcp-locked relay; do
  docker compose logs --no-log-prefix "$s" > "$WORK/out/$s.log" 2>&1
done
docker compose --profile check run --rm --no-deps check verify || failed=1
grep -h -E '"level": ?"WARNING"|WARNING|serving' "$WORK/out/mcp-locked.log" | grep -v audit_version | head -5 | sed 's/^/  /'

[ $failed -eq 0 ] && echo "== CLUSTER CHECKS OK ==" || { echo "== CLUSTER CHECKS FAILED =="; exit 1; }
