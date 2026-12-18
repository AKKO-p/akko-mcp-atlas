#!/bin/bash
# Turns Kerberos on in the Atlas of the image, then starts it as the image does (ATLAS_START).
#   ATLAS_CONF   the directory of atlas-application.properties
#   ATLAS_START  the command that starts Atlas and keeps the container running
# Atlas authenticates SPNEGO with HTTP/localhost, keeps its file accounts (the check seeds as
# admin, with Basic), and lets mcp-atlas act as alice and bob (doAs); intruder has no rule.
# The simple authorizer gives alice the DATA_SCIENTIST role, and bob none: what Atlas serves
# each of them tells whom it served. ATLAS_ADMIN_PASSWORD is the admin account's password.
set -euo pipefail
P="$ATLAS_CONF/atlas-application.properties"
set_property() {
  sed -i "/^$(printf '%s' "$1" | sed 's/[.]/[.]/g')=/d" "$P"
  printf '%s=%s\n' "$1" "$2" >> "$P"
}
[ -z "$(tail -c1 "$P")" ] || echo >> "$P"
set_property atlas.authentication.method.kerberos true
set_property atlas.authentication.method.kerberos.principal HTTP/localhost@IT.TEST
set_property atlas.authentication.method.kerberos.keytab /keytabs/atlas.keytab
set_property atlas.authentication.method.kerberos.name.rules DEFAULT
set_property atlas.authentication.principal atlas/localhost@IT.TEST
set_property atlas.authentication.keytab /keytabs/atlas.keytab
set_property atlas.authentication.method.file true
set_property atlas.authentication.method.trustedproxy true
set_property atlas.proxyuser.mcp-atlas.hosts '*'
set_property atlas.proxyuser.mcp-atlas.users alice,bob
POLICY="$ATLAS_CONF/atlas-simple-authz-policy.json"
"$(command -v python3 || command -v python)" - "$POLICY" <<'PY'
import json, sys
path = sys.argv[1]
with open(path) as f:
    policy = json.load(f)
policy.setdefault("userRoles", {})["alice"] = ["DATA_SCIENTIST"]
with open(path, "w") as f:
    json.dump(policy, f, indent=2)
PY
# The admin account the check seeds with (Basic), its password given by the run.
CREDS="$ATLAS_CONF/users-credentials.properties"
digest=$(printf '%s{admin}' "$ATLAS_ADMIN_PASSWORD" | sha256sum | cut -d' ' -f1)
sed -i '/^admin=/d' "$CREDS"
printf 'admin=ADMIN::%s\n' "$digest" >> "$CREDS"
unset digest
echo "atlas: Kerberos on, doAs for mcp-atlas (alice, bob)"
exec bash -c "$ATLAS_START"
