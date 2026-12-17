#!/usr/bin/env bash
# The integration test: builds the image from this repository (or uses MCP_IMAGE), starts a
# disposable Keycloak and Apache Atlas with the servers, runs check.py inside the network, checks
# that the logs hold no token and no secret, and removes everything unless KEEP=1.
#
#   integration/run.sh
#   COMPOSE_PROJECT_NAME=my-run MCP_IMAGE=akko-mcp-atlas:0.1.0 integration/run.sh
#   ATLAS_IMAGE=atlas-it:2.5.0 ATLAS_EXPECTED_VERSION=2.5.0 integration/run.sh
#
# ATLAS_IMAGE is an Atlas built by atlas/Dockerfile; by default, the pinned image of 2.3.0.
# Atlas takes a few minutes to start (embedded HBase, Solr and Kafka) and about 3 GiB of memory.
set -uo pipefail
cd "$(dirname "$0")"
export COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-akko-mcp-atlas-it}"
secret() { head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n'; }
export MCP_CLIENT_SECRET="$(secret)" INTEGRATION_PASSWORD="$(secret)" KEYCLOAK_ADMIN_PASSWORD="$(secret)"
failed=0
began=$(date +%s)
SERVERS="mcp-service mcp-jwt"
cleanup() {
  if [ "${KEEP:-0}" = "1" ]; then echo "KEEP=1: project $COMPOSE_PROJECT_NAME left running"; return; fi
  docker compose --profile check down -v --remove-orphans >/dev/null 2>&1
  echo "== project $COMPOSE_PROJECT_NAME removed: $(docker ps -aq --filter "label=com.docker.compose.project=$COMPOSE_PROJECT_NAME" | wc -l | tr -d ' ') containers left"
}
trap cleanup EXIT

if [ -z "${MCP_IMAGE:-}" ]; then
  echo "== 0. Build the image from this repository"
  docker compose build --quiet mcp-service || exit 1
fi

echo "== 1. Start (project $COMPOSE_PROJECT_NAME, Atlas ${ATLAS_IMAGE:-the pinned image of 2.3.0})"
start=$(date +%s)
if ! docker compose up -d --no-build --wait --wait-timeout 900; then
  docker compose ps -a; docker compose logs --tail 80; exit 1
fi
echo "  all services healthy in $(( $(date +%s) - start )) s"

echo "== 2. Memory at rest"
docker stats --no-stream --format '  {{.Name}} {{.MemUsage}}' $(docker compose ps -q) | sed "s/$COMPOSE_PROJECT_NAME-//"

echo "== 3. Checks"
docker compose --profile check run --rm --no-deps check || failed=1

echo "== 4. Logs"
logs=$(docker compose logs $SERVERS)
if grep -q 'eyJ' <<<"$logs"; then echo "  FAIL  a token is in the server logs"; failed=1; else echo "  OK    no token in the server logs"; fi
if grep -q "$MCP_CLIENT_SECRET" <<<"$logs"; then echo "  FAIL  the client secret is in the logs"; failed=1; else echo "  OK    no client secret in the server logs"; fi
if grep -q 'admin:admin\|Basic YWRtaW46' <<<"$logs"; then echo "  FAIL  the Atlas password is in the logs"; failed=1; else echo "  OK    no Atlas credential in the server logs"; fi
# The audit names each verified caller, in service mode too, beside the account Atlas saw.
audit=$(docker compose logs mcp-service | grep '"tool":"get_server_info"' | head -1)
if grep -q '"subject":"alice"' <<<"$audit" && grep -q '"atlas_user":"admin"' <<<"$audit"; then
  echo "  OK    the audit line names the caller (alice) and the Atlas account (admin)"
else
  echo "  FAIL  no audit line of alice's get_server_info naming her and the account: $audit"; failed=1
fi
grep -E "WARNING|serving" <<<"$logs" | sed 's/^/  /'
echo "  the run took $(( $(date +%s) - began )) s"

[ $failed -eq 0 ] && echo "== INTEGRATION OK ==" || { echo "== INTEGRATION FAILED =="; exit 1; }
