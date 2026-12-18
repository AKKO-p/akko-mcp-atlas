#!/usr/bin/env bash
# The impersonation mode (Kerberos and doAs) against a Kerberized Atlas: a KDC of the run, an
# Atlas with Kerberos turned on, Keycloak for the callers' tokens. Proves:
#   - Atlas honours the server's doAs: the server starts and is ready, each caller is served
#     as themself (alice reads, bob is refused), and the audit names each one;
#   - Atlas silent: the server is up and not ready (atlas_unreachable), a call is refused;
#     started before Atlas answers, it is ready once Atlas has served the check;
#   - doAs not honoured (a principal no rule names, a check user the rule leaves out), or the
#     server's account refused by the KDC (a wrong keytab): the server does not start;
#   - every audit line is valid against docs/audit-schema-v2.json, no secret in the logs.
#
#   integration/kerberos/run.sh
#
# The Atlas is the Apache Atlas 2.3.0 of the nightly integration unless ATLAS_IMAGE says
# another, with ATLAS_CONF (the directory of atlas-application.properties) and ATLAS_START
# (the command that starts it and keeps the container running), for example an Atlas shipped
# in a Hadoop distribution, built as an image of your own:
#
#   ATLAS_IMAGE=registry.example/atlas:2.1 ATLAS_CONF=/opt/atlas/conf \
#     ATLAS_START=/usr/local/bin/start-atlas.sh EXPECT_ATLAS_VERSION=2.1 integration/kerberos/run.sh
#
# MCP_IMAGE tests an image rather than one built from this repository; KEEP=1 leaves it all.
# Atlas takes a few minutes to start and about 2.5 GiB of memory.
set -uo pipefail
cd "$(dirname "$0")"
export COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-akko-mcp-atlas-kerberos}"
export MCP_IMAGE="${MCP_IMAGE:-akko-mcp-atlas:integration}"
secret() { head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n'; }
export MCP_CLIENT_SECRET="$(secret)" INTEGRATION_PASSWORD="$(secret)" KEYCLOAK_ADMIN_PASSWORD="$(secret)"
export ATLAS_ADMIN_PASSWORD="Kx$(secret)"
WORK=$(mktemp -d) && export WORK
mkdir -p "$WORK/out"
chown 10001 "$WORK/out" 2>/dev/null || chmod a+rwx "$WORK/out"
failed=0
began=$(date +%s)
cleanup() {
  if [ "${KEEP:-0}" = "1" ]; then echo "KEEP=1: project $COMPOSE_PROJECT_NAME and $WORK left"; return; fi
  docker compose --profile check --profile start down -v --remove-orphans --rmi local >/dev/null 2>&1
  rm -rf "$WORK"
  echo "== project $COMPOSE_PROJECT_NAME removed: $(docker ps -aq --filter "label=com.docker.compose.project=$COMPOSE_PROJECT_NAME" | wc -l | tr -d ' ') containers left"
}
trap cleanup EXIT

if [ "$MCP_IMAGE" = "akko-mcp-atlas:integration" ]; then
  echo "== 0. Build the image from this repository"
  docker build --quiet -t "$MCP_IMAGE" ../.. >/dev/null || exit 1
fi

echo "== 1. Start (project $COMPOSE_PROJECT_NAME)"
if ! docker compose up -d --build --wait --wait-timeout 1200; then
  docker compose ps -a; docker compose logs --tail 60; exit 1
fi
echo "  all services up in $(( $(date +%s) - began )) s"
docker stats --no-stream --format '  {{.Name}} {{.MemUsage}}' $(docker compose ps -q) | sed "s/$COMPOSE_PROJECT_NAME-//"

echo "== 2. Checks"
docker compose --profile check run --rm --no-deps check run || failed=1

echo "== 3. doAs not honoured: the server must not start"
for s in mcp-intruder mcp-stranger mcp-badkeytab; do
  timeout 120 docker compose --profile start run --rm --no-deps "$s" > "$WORK/out/$s.log" 2>&1
  code=$?
  if [ $code -ne 0 ] && [ $code -ne 124 ] && grep -q "atlas does not honour the server's doAs" "$WORK/out/$s.log"; then
    echo "  OK    $s: refused to start (exit $code)"
  else
    echo "  FAIL  $s: exit $code"; tail -5 "$WORK/out/$s.log" | sed 's/^/        /'; failed=1
  fi
  grep -h "does not honour" "$WORK/out/$s.log" | head -1 | sed 's/^/        /'
done

echo "== 4. The logs and the audit"
for s in mcp-imp mcp-unreachable mcp-late atlas; do
  docker compose logs --no-log-prefix "$s" > "$WORK/out/$s.log" 2>&1
done
docker compose --profile check run --rm --no-deps check verify || failed=1
grep -h -E "doAs|not ready" "$WORK/out/mcp-imp.log" "$WORK/out/mcp-unreachable.log" \
  | grep -v audit_version | sort -u | head -4 | sed 's/^/  /'
echo "  the run took $(( $(date +%s) - began )) s"

[ $failed -eq 0 ] && echo "== KERBEROS CHECKS OK ==" || { echo "== KERBEROS CHECKS FAILED =="; exit 1; }
