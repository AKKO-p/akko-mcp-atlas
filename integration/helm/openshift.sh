#!/usr/bin/env bash
# The chart on OpenShift, in the current project (oc project), as an unprivileged user:
#   - the UBI 9 image built in the project by a BuildConfig (Docker strategy) from
#     Dockerfile.ubi9 and the wheelhouse (run bash scripts/wheelhouse.sh first);
#   - the chart installed with its defaults for OpenShift, in the service mode, under the SCC
#     restricted-v2: the pod runs, not as root, with the project's arbitrary uid;
#   - fail-closed with nothing to reach: Atlas at an address that answers nothing and an
#     identity provider that cannot be reached. /health answers 200, /ready 503
#     (atlas_unreachable), the MCP port 401 without a token, and the pod is never restarted.
#
#   bash scripts/wheelhouse.sh && bash integration/helm/openshift.sh
#
# NS (default: the current project) and RELEASE (default: mcp-atlas-check) choose where;
# KEEP=1 leaves the release, the BuildConfig and the image stream. Needs oc, helm and python3.
# Nothing secret is printed: the account's password is generated in the project's Secret.
set -uo pipefail
cd "$(dirname "$0")/../.."
ROOT=$PWD
NS="${NS:-$(oc project -q)}"
RELEASE="${RELEASE:-mcp-atlas-check}"
BUILD="$RELEASE-ubi9"
failed=0
pass() { echo "  PASS  $*"; }
fail() { echo "  FAIL  $*"; failed=1; }
oc whoami >/dev/null 2>&1 || { echo "oc is not logged in" >&2; exit 1; }
[ -d wheelhouse ] || { echo "no wheelhouse: run bash scripts/wheelhouse.sh first" >&2; exit 1; }
if helm status "$RELEASE" -n "$NS" >/dev/null 2>&1; then
  echo "release $RELEASE exists in $NS: RELEASE=... to choose another" >&2; exit 1
fi
work=$(mktemp -d)
cleanup() {
  if [ "${KEEP:-0}" = "1" ]; then echo "KEEP=1: release $RELEASE, BuildConfig $BUILD left in $NS"; rm -rf "$work"; return; fi
  helm uninstall "$RELEASE" -n "$NS" --wait >/dev/null 2>&1
  oc -n "$NS" delete pod "$RELEASE-akko-mcp-atlas-test" --ignore-not-found >/dev/null 2>&1
  oc -n "$NS" delete secret "$RELEASE-secrets" --ignore-not-found >/dev/null 2>&1
  oc -n "$NS" delete bc/"$BUILD" is/"$BUILD" --ignore-not-found >/dev/null 2>&1
  rm -rf "$work"
  echo "== removed: $(oc -n "$NS" get all -l app.kubernetes.io/instance="$RELEASE" -o name 2>/dev/null | wc -l | tr -d ' ') objects of $RELEASE left"
}
trap cleanup EXIT

echo "== 1. The UBI 9 image, built in project $NS"
context="$work/context"
mkdir -p "$context/requirements"
cp -R akko_mcp_atlas wheelhouse pyproject.toml README.md LICENSE NOTICE "$context/"
cp requirements/*.txt "$context/requirements/"
cp Dockerfile.ubi9 "$context/Dockerfile"
find "$context" -name __pycache__ -prune -exec rm -rf {} +
oc -n "$NS" apply -f - >/dev/null <<EOF
apiVersion: image.openshift.io/v1
kind: ImageStream
metadata: {name: $BUILD}
---
apiVersion: build.openshift.io/v1
kind: BuildConfig
metadata: {name: $BUILD}
spec:
  source: {type: Binary}
  strategy: {type: Docker, dockerStrategy: {dockerfilePath: Dockerfile}}
  output: {to: {kind: ImageStreamTag, name: "$BUILD:check"}}
  resources: {limits: {memory: 2Gi}}
EOF
start=$(date +%s)
if oc -n "$NS" start-build "$BUILD" --from-dir="$context" --wait --follow >"$work/build" 2>&1; then
  pass "BuildConfig (Docker strategy, Dockerfile.ubi9): image built in $(( $(date +%s) - start )) s"
else
  tail -20 "$work/build"; fail "the build"; exit 1
fi
repository=$(oc -n "$NS" get is "$BUILD" -o jsonpath='{.status.dockerImageRepository}')
digest=$(oc -n "$NS" get istag "$BUILD:check" -o jsonpath='{.image.metadata.name}')

echo "== 2. The chart, service mode, nothing to reach"
oc -n "$NS" create secret generic "$RELEASE-secrets" \
  --from-literal=atlas-password="$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')" >/dev/null
if helm install "$RELEASE" charts/akko-mcp-atlas -n "$NS" \
    --set image.repository="$repository" --set image.digest="$digest" \
    --set atlas.urls[0]=https://atlas.invalid:21443 --set atlas.identityMode=service \
    --set atlas.user=mcp-reader --set existingSecret.name="$RELEASE-secrets" \
    --set auth.jwksUrl=https://idp.invalid/realms/r/protocol/openid-connect/certs \
    --set auth.issuer=https://idp.invalid/realms/r --set auth.audience=akko-mcp-atlas \
    --set resources.requests.cpu=50m --set resources.requests.memory=128Mi \
    >"$work/install" 2>&1; then
  pass "helm install (no SCC, no securityContext set by hand)"
else
  cat "$work/install"; fail "helm install"; exit 1
fi
pod=""
for _ in $(seq 60); do
  pod=$(oc -n "$NS" get pod -l app.kubernetes.io/instance="$RELEASE",app.kubernetes.io/component=server \
    -o jsonpath='{.items[0].metadata.name}' 2>/dev/null)
  [ -n "$pod" ] && [ "$(oc -n "$NS" get pod "$pod" -o jsonpath='{.status.phase}')" = Running ] && break
  sleep 3
done
[ -n "$pod" ] && [ "$(oc -n "$NS" get pod "$pod" -o jsonpath='{.status.phase}')" = Running ] \
  && pass "pod $pod Running" || { oc -n "$NS" get events --sort-by=.lastTimestamp | tail -10; fail "the pod does not run"; exit 1; }

scc=$(oc -n "$NS" get pod "$pod" -o jsonpath='{.metadata.annotations.openshift\.io/scc}')
[ "$scc" = restricted-v2 ] && pass "SCC: $scc" || fail "SCC: $scc"
uid=$(oc -n "$NS" exec "$pod" -c server -- id -u 2>/dev/null)
[ -n "$uid" ] && [ "$uid" != 0 ] && pass "the server runs as uid $uid, not root (the project's range)" || fail "uid: $uid"
ro=$(oc -n "$NS" get pod "$pod" -o jsonpath='{.spec.containers[0].securityContext.readOnlyRootFilesystem} {.spec.containers[0].securityContext.allowPrivilegeEscalation}')
[ "$ro" = "true false" ] && pass "read-only root filesystem, no privilege escalation" || fail "securityContext: $ro"

sleep 20  # a few readiness probes
probe() { oc -n "$NS" exec "$pod" -c server -- python -I -c "
import sys, urllib.request, urllib.error
try:
    r = urllib.request.urlopen(sys.argv[1], timeout=10); print(r.status, r.read().decode()[:200])
except urllib.error.HTTPError as e:
    print(e.code, e.read().decode()[:200])
" "$1" 2>&1; }
health=$(probe http://127.0.0.1:3001/health)
[ "${health%% *}" = 200 ] && pass "/health: $health" || fail "/health: $health"
ready=$(probe http://127.0.0.1:3001/ready)
case "$ready" in 503*atlas_unreachable*) pass "/ready: $ready";; *) fail "/ready: $ready";; esac
door=$(oc -n "$NS" exec "$pod" -c server -- python -I -c "
import json, urllib.request, urllib.error
body = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}).encode()
req = urllib.request.Request('http://127.0.0.1:3000/mcp', body, {'Content-Type': 'application/json', 'Accept': 'application/json, text/event-stream'})
try:
    print(urllib.request.urlopen(req, timeout=10).status)
except urllib.error.HTTPError as e:
    print(e.code)
" 2>&1)
[ "$door" = 401 ] && pass "the MCP port without a token: $door" || fail "the MCP port without a token: $door"
notready=$(oc -n "$NS" get pod "$pod" -o jsonpath='{.status.containerStatuses[0].ready} {.status.containerStatuses[0].restartCount}')
[ "$notready" = "false 0" ] && pass "the pod is not ready and was never restarted" || fail "ready, restarts: $notready"
oc -n "$NS" logs "$pod" -c server > "$work/log" 2>&1
if grep -q -E 'eyJ[A-Za-z0-9_-]{10,}|Basic [A-Za-z0-9+/=]{8,}' "$work/log"; then fail "a token in the log"; else pass "no token in the log"; fi
grep -E "WARNING|serving|not ready" "$work/log" | sort -u | head -5 | sed 's/^/        /'

[ $failed -eq 0 ] && echo "== OPENSHIFT CHECKS OK ==" || { echo "== OPENSHIFT CHECKS FAILED =="; exit 1; }
