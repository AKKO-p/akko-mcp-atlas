#!/usr/bin/env bash
# The server through a Knox gateway in front of an Atlas 2.1 shipped in a Hadoop distribution,
# on the Kubernetes cluster that runs them. Knox publishes Atlas in two topologies, as the
# distribution does: one for API clients with a password (Basic, the directory), one for API
# clients with a JWT (Knox's JWT provider: the issuer's JWKS, the issuer, the audience atlas).
# Knox authenticates to Atlas with Kerberos and asks it to serve each request as the user (doAs).
#
# The run starts, in NAMESPACE, a disposable Keycloak (two realms: `integration`, whose tokens
# Knox accepts, and `other`, an issuer Knox does not know), five servers and a check pod, then
# runs check.py in three phases:
#   up    Knox's token topology called straight (issuer, audience, expiry); the jwt mode (each
#         caller with their own rights, Atlas refusing one of them); the service mode (Basic);
#         a 401 of Knox, a 403 of Atlas and a wrong CA, each with its /ready code;
#   down  Atlas stopped behind Knox (ATLAS_STOP_CMD), when given;
#   back  Atlas started again (ATLAS_START_CMD).
# Then it checks the servers' logs (no token, no secret; the audit names each caller) and, with
# ATLAS_AUDIT_CMD, Atlas's own audit. Everything it made is removed unless KEEP=1.
#
# What the cluster must provide (Knox's token topology must already name this run's issuer,
# https://$IDP_NAME.$NAMESPACE.svc.cluster.local:8443/realms/integration, and trust the CA that
# signed IDP_TLS_SECRET; it keeps Knox's defaults, the user in sub and RS256, and the run's realm
# puts the user name in sub):
#   NAMESPACE           where the run's objects live; Knox reads the JWKS there
#   KNOX_URL            https://<knox>:8443/gateway
#   KNOX_CA_FILE        the CA that signed Knox's certificate
#   API_TOPOLOGY        Basic topology (default cdp-proxy-api)
#   TOKEN_TOPOLOGY      JWT topology (default cdp-proxy-token)
#   IDP_NAME            the Keycloak's Service name (default knox-it-idp)
#   IDP_TLS_SECRET      a kubernetes.io/tls Secret in NAMESPACE for that name
#   IDP_CA_FILE         the CA that signed it
#   READER, DENIED      a user Atlas lets read, and a user it refuses (both known to Knox's
#                       directory for the 403 check in service mode)
#   SERVICE_USER, SERVICE_PASSWORD_FILE, DENIED_PASSWORD_FILE
#                       the Basic account of the service mode, and DENIED's password
#   MCP_IMAGE           the server's image, pullable by the cluster
#   ATLAS_STOP_CMD, ATLAS_START_CMD, ATLAS_AUDIT_CMD   optional shell commands (see above)
# Secrets are generated for the run or read from files, passed to the cluster as Secrets, and
# never printed.
set -uo pipefail
cd "$(dirname "$0")"
: "${NAMESPACE:?}" "${KNOX_URL:?}" "${KNOX_CA_FILE:?}" "${IDP_TLS_SECRET:?}" "${IDP_CA_FILE:?}"
: "${READER:?}" "${DENIED:?}" "${SERVICE_USER:?}" "${SERVICE_PASSWORD_FILE:?}" "${DENIED_PASSWORD_FILE:?}" "${MCP_IMAGE:?}"
API_TOPOLOGY=${API_TOPOLOGY:-cdp-proxy-api}
TOKEN_TOPOLOGY=${TOKEN_TOPOLOGY:-cdp-proxy-token}
IDP_NAME=${IDP_NAME:-knox-it-idp}
KEYCLOAK_IMAGE=${KEYCLOAK_IMAGE:-quay.io/keycloak/keycloak:26.7.5@sha256:37dbaf6f0722c9ec246335f36e1ef8b2e6cb960f7c27e0d8c615121a3d475a85}
LABEL=app.kubernetes.io/part-of=mcp-knox-it
ISSUER="https://$IDP_NAME.$NAMESPACE.svc.cluster.local:8443/realms/integration"
K="kubectl -n $NAMESPACE"
OUT=${OUT:-$(mktemp -d)}; mkdir -p "$OUT"
failed=0
secret() { head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n'; }
cleanup() {
  if [ "${KEEP:-0}" = "1" ]; then echo "KEEP=1: the run's objects are left (label $LABEL)"; return; fi
  $K delete pod,service,deployment,configmap,secret -l "$LABEL" --ignore-not-found --wait=false >/dev/null 2>&1
  echo "== the run's objects removed (label $LABEL)"
}
trap cleanup EXIT

echo "== 1. Secrets, certificates and realms"
T=$(mktemp -d); chmod 700 "$T"
secret > "$T/client-secret"; secret > "$T/integration-password"; secret > "$T/keycloak-admin"
cp "$SERVICE_PASSWORD_FILE" "$T/service-password"; cp "$DENIED_PASSWORD_FILE" "$T/denied-password"
echo "wrong-$(secret)" > "$T/wrong-password"
$K create secret generic knox-it-secrets --from-file="$T" --dry-run=client -o yaml | $K label --local -f - "$LABEL" -o yaml | $K apply -f - >/dev/null
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj "/CN=another CA" -keyout "$T/other.key" -out "$T/other-ca.crt" >/dev/null 2>&1
$K create configmap knox-it-certs --from-file=idp-ca.crt="$IDP_CA_FILE" --from-file=knox-ca.crt="$KNOX_CA_FILE" \
  --from-file=other-ca.crt="$T/other-ca.crt" --from-file=check.py=check.py --dry-run=client -o yaml \
  | $K label --local -f - "$LABEL" -o yaml | $K apply -f - >/dev/null
rm -rf "$T"
python3 - "$READER" "$DENIED" > "$OUT/realms.json" <<'PY'
import copy, json, sys
reader, denied = sys.argv[1:3]
base = json.load(open("../keycloak-realm.json"))
for u, name in zip(base["users"], (reader, denied)):
    u["username"], u["email"] = name, f"{name}@integration.example.com"
clients = {c["clientId"]: c for c in base["clients"]}
# sub = the user name, as Knox reads it by default (knox.token.principal.claim sub) and as the
# server reads it by default (MCP_JWT_USER_CLAIM sub): a mapper of the user name to sub, and no
# "basic" client scope, whose sub is Keycloak's internal id (a UUID).
for c in base["clients"]:
    c.setdefault("protocolMappers", []).append({
        "name": "sub-username", "protocol": "openid-connect", "protocolMapper": "oidc-usermodel-property-mapper",
        "config": {"user.attribute": "username", "claim.name": "sub", "jsonType.label": "String",
                   "access.token.claim": "true", "id.token.claim": "true", "introspection.token.claim": "true"}})
    c["defaultClientScopes"] = ["profile", "roles", "web-origins", "acr"]
for name in ("mcp-host", "atlas-cli"):  # tokens that expire in 20 s, for the expiry checks
    short = copy.deepcopy(clients[name])
    short["clientId"] = f"{name}-short"
    short.setdefault("attributes", {})["access.token.lifespan"] = "20"
    base["clients"].append(short)
other = copy.deepcopy(base)
other["realm"] = "other"  # same users and clients, another issuer and other keys
print(json.dumps({"integration.json": json.dumps(base), "other.json": json.dumps(other)}))
PY
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(json.dumps({"apiVersion":"v1","kind":"ConfigMap","metadata":{"name":"knox-it-realms","labels":{"app.kubernetes.io/part-of":"mcp-knox-it"}},"data":d}))' "$OUT/realms.json" | $K apply -f - >/dev/null

echo "== 2. Keycloak ($ISSUER)"
$K apply -f - >/dev/null <<YAML
apiVersion: v1
kind: Service
metadata: { name: $IDP_NAME, labels: { app.kubernetes.io/part-of: mcp-knox-it } }
spec:
  selector: { app: $IDP_NAME }
  ports: [{ name: https, port: 8443, targetPort: 8443 }]
---
apiVersion: apps/v1
kind: Deployment
metadata: { name: $IDP_NAME, labels: { app.kubernetes.io/part-of: mcp-knox-it } }
spec:
  replicas: 1
  selector: { matchLabels: { app: $IDP_NAME } }
  template:
    metadata: { labels: { app: $IDP_NAME, app.kubernetes.io/part-of: mcp-knox-it } }
    spec:
      containers:
        - name: keycloak
          image: $KEYCLOAK_IMAGE
          args: [start-dev, --import-realm, --https-certificate-file=/tls/tls.crt, --https-certificate-key-file=/tls/tls.key]
          env:
            - { name: KC_HOSTNAME, value: "https://$IDP_NAME.$NAMESPACE.svc.cluster.local:8443" }
            - { name: KC_HOSTNAME_BACKCHANNEL_DYNAMIC, value: "true" }
            - { name: KC_BOOTSTRAP_ADMIN_USERNAME, value: admin }
            - { name: KC_BOOTSTRAP_ADMIN_PASSWORD, valueFrom: { secretKeyRef: { name: knox-it-secrets, key: keycloak-admin } } }
            - { name: MCP_CLIENT_SECRET, valueFrom: { secretKeyRef: { name: knox-it-secrets, key: client-secret } } }
            - { name: INTEGRATION_PASSWORD, valueFrom: { secretKeyRef: { name: knox-it-secrets, key: integration-password } } }
            - { name: JAVA_OPTS_KC_HEAP, value: "-Xms64m -Xmx448m" }
          ports: [{ containerPort: 8443 }]
          readinessProbe:
            httpGet: { scheme: HTTPS, port: 8443, path: /realms/other/protocol/openid-connect/certs }
            periodSeconds: 5
            failureThreshold: 60
          resources: { requests: { cpu: 100m, memory: 512Mi }, limits: { memory: 768Mi } }
          volumeMounts:
            - { name: tls, mountPath: /tls, readOnly: true }
            - { name: realms, mountPath: /opt/keycloak/data/import, readOnly: true }
      volumes:
        - { name: tls, secret: { secretName: $IDP_TLS_SECRET } }
        - { name: realms, configMap: { name: knox-it-realms } }
YAML
$K rollout status "deployment/$IDP_NAME" --timeout=300s >/dev/null || { $K logs "deployment/$IDP_NAME" --tail=40; exit 1; }
echo "  ready"

echo "== 3. Servers"
server() {  # server <name> <mode> <topology> <CA file in knox-it-certs> [extra env as name=value...]
  local name=$1 mode=$2 topo=$3 ca=$4; shift 4
  local env="
            - { name: ATLAS_URL, value: \"$KNOX_URL/$topo/atlas\" }
            - { name: ATLAS_IDENTITY_MODE, value: $mode }
            - { name: ATLAS_CA_BUNDLE, value: /certs/$ca }
            - { name: SSL_CERT_FILE, value: /certs/idp-ca.crt }
            - { name: MCP_JWKS_URL, value: \"$ISSUER/protocol/openid-connect/certs\" }
            - { name: MCP_OIDC_ISSUER, value: \"$ISSUER\" }
            - { name: MCP_OIDC_AUDIENCE, value: akko-mcp-atlas }
            - { name: MCP_LOG_FORMAT, value: json }
            - { name: MCP_READY_CACHE_SECONDS, value: \"0\" }"
  for kv in "$@"; do env="$env
            - { name: ${kv%%=*}, value: \"${kv#*=}\" }"; done
  $K apply -f - >/dev/null <<YAML
apiVersion: v1
kind: Pod
metadata: { name: knox-it-$name, labels: { app.kubernetes.io/part-of: mcp-knox-it, knox-it: server } }
spec:
  securityContext: { runAsNonRoot: true, runAsUser: 10001, seccompProfile: { type: RuntimeDefault } }
  containers:
    - name: server
      image: $MCP_IMAGE
      env: $env
      securityContext: { readOnlyRootFilesystem: true, allowPrivilegeEscalation: false, capabilities: { drop: [ALL] } }
      resources: { requests: { cpu: 20m, memory: 96Mi }, limits: { memory: 256Mi } }
      volumeMounts:
        - { name: certs, mountPath: /certs, readOnly: true }
        - { name: secrets, mountPath: /secrets, readOnly: true }
        - { name: tmp, mountPath: /tmp }
  volumes:
    - { name: certs, configMap: { name: knox-it-certs } }
    - { name: secrets, secret: { secretName: knox-it-secrets } }
    - { name: tmp, emptyDir: {} }
YAML
}
EXCHANGE=(ATLAS_TOKEN_EXCHANGE_URL="$ISSUER/protocol/openid-connect/token" ATLAS_TOKEN_EXCHANGE_CLIENT_ID=akko-mcp-atlas
  ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET_FILE=/secrets/client-secret ATLAS_TOKEN_EXCHANGE_AUDIENCE=atlas
  ATLAS_TOKEN_EXCHANGE_VERIFY=/certs/idp-ca.crt)
server jwt jwt "$TOKEN_TOPOLOGY" knox-ca.crt "${EXCHANGE[@]}"
server badca jwt "$TOKEN_TOPOLOGY" other-ca.crt "${EXCHANGE[@]}"
server service service "$API_TOPOLOGY" knox-ca.crt ATLAS_USER="$SERVICE_USER" ATLAS_PASSWORD_FILE=/secrets/service-password
server badpass service "$API_TOPOLOGY" knox-ca.crt ATLAS_USER="$SERVICE_USER" ATLAS_PASSWORD_FILE=/secrets/wrong-password
server denied service "$API_TOPOLOGY" knox-ca.crt ATLAS_USER="$DENIED" ATLAS_PASSWORD_FILE=/secrets/denied-password
$K apply -f - >/dev/null <<YAML
apiVersion: v1
kind: Pod
metadata: { name: knox-it-check, labels: { app.kubernetes.io/part-of: mcp-knox-it } }
spec:
  securityContext: { runAsNonRoot: true, runAsUser: 10001 }
  containers:
    - name: check
      image: $MCP_IMAGE
      command: [python, -c, "import time; time.sleep(10**6)"]
      env:
        - { name: INTEGRATION_PASSWORD, valueFrom: { secretKeyRef: { name: knox-it-secrets, key: integration-password } } }
      resources: { requests: { cpu: 20m, memory: 64Mi }, limits: { memory: 256Mi } }
      volumeMounts: [{ name: certs, mountPath: /certs, readOnly: true }]
  volumes: [{ name: certs, configMap: { name: knox-it-certs } }]
YAML
$K wait --for=condition=Ready pod -l knox-it=server --timeout=180s >/dev/null 2>&1 || true
$K wait --for=condition=Ready pod/knox-it-check --timeout=180s >/dev/null || exit 1
$K get pod -l "$LABEL" --no-headers | awk '{print "  " $1, $3}'
ip() { $K get pod "knox-it-$1" -o jsonpath='{.status.podIP}'; }
CHECK_ENV=(IDP_ISSUER="$ISSUER" READER="$READER" DENIED="$DENIED" KNOX_URL="$KNOX_URL" TOKEN_TOPOLOGY="$TOKEN_TOPOLOGY")
for s in jwt service badpass denied badca; do CHECK_ENV+=("MCP_${s^^}=http://$(ip "$s"):3000/mcp"); done
phase() { echo "== check.py $1"; $K exec knox-it-check -- env "${CHECK_ENV[@]}" python -I /certs/check.py "$1" | tee "$OUT/check-$1.log" || failed=1; }

phase up
if [ -n "${ATLAS_STOP_CMD:-}" ] && [ -n "${ATLAS_START_CMD:-}" ]; then
  echo "== Atlas stopped: $ATLAS_STOP_CMD"; bash -c "$ATLAS_STOP_CMD" >/dev/null || failed=1
  phase down
  echo "== Atlas started: $ATLAS_START_CMD"; bash -c "$ATLAS_START_CMD" >/dev/null || failed=1
  phase back
else
  echo "== SKIPPED: Atlas stopped behind Knox (ATLAS_STOP_CMD and ATLAS_START_CMD not given)"
fi

echo "== 4. Logs and audit"
for s in jwt service badpass denied badca; do $K logs "knox-it-$s" > "$OUT/server-$s.log" 2>&1; done
logs=$(cat "$OUT"/server-*.log)
grep -q 'eyJ' <<<"$logs" && { echo "  FAIL  a token is in the server logs"; failed=1; } || echo "  OK    no token in the server logs"
s=$($K get secret knox-it-secrets -o jsonpath='{.data.client-secret}' | base64 -d)
p=$($K get secret knox-it-secrets -o jsonpath='{.data.service-password}' | base64 -d)
{ grep -qF "$s" <<<"$logs" || grep -qF "$p" <<<"$logs"; } && { echo "  FAIL  a secret is in the server logs"; failed=1; } || echo "  OK    no client secret, no password in the server logs"
unset s p
audit() {  # audit <server> <subject> <atlas_user> <tool> <ok> : the line of that call
  python3 - "$OUT/server-$1.log" "$2" "$3" "$4" "$5" <<'PY'
import json, sys
path, subject, atlas_user, tool, ok = sys.argv[1:]
for line in open(path):
    try:
        d = json.loads(line)
    except ValueError:
        continue
    d = d.get("audit", d)
    if d.get("event") == "tool_call" and d.get("tool") == tool and d.get("subject") == subject \
            and d.get("atlas_user") == atlas_user and str(d.get("ok")).lower() == ok:
        print(json.dumps({k: d.get(k) for k in ("tool", "subject", "atlas_user", "identity_mode", "ok", "error")}))
        sys.exit(0)
sys.exit(1)
PY
}
a() {  # a <label> <audit args...>
  local l; if l=$(audit "${@:2}"); then echo "  OK    $1: $l"; else echo "  FAIL  $1: no such line"; failed=1; fi
}
a "jwt audit names $READER, read as $READER" jwt "$READER" "$READER" get_entity true
a "jwt audit names $DENIED, refused" jwt "$DENIED" "$DENIED" get_entity false
a "service audit names the caller and the account" service "$DENIED" "$SERVICE_USER" search_entities true
if [ -n "${ATLAS_AUDIT_CMD:-}" ]; then
  n=$(bash -c "$ATLAS_AUDIT_CMD" | grep -c "|$READER|.*doAs=$READER" || true)
  [ "${n:-0}" -ge 1 ] && echo "  OK    Atlas's audit: $n request(s) served as $READER through Knox (doAs)" \
    || { echo "  FAIL  Atlas's audit has no request served as $READER"; failed=1; }
fi
echo "  logs and checks kept in $OUT"
[ $failed -eq 0 ] && echo "== KNOX INTEGRATION OK ==" || { echo "== KNOX INTEGRATION FAILED =="; exit 1; }
