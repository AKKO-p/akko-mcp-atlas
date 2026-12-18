#!/bin/sh
# The realm of the run, created at each start with a random master key, and the keytabs the
# checks use, written to /keytabs:
#   atlas.keytab     HTTP/localhost (Atlas's SPNEGO) and atlas/localhost (Atlas's own login)
#   mcp.keytab       mcp-atlas/localhost, the server's account, allowed to act as alice and bob
#   intruder.keytab  intruder/localhost, an account no proxy-user rule names
# The keytabs are readable by every uid of the run (Atlas, the servers): a disposable realm.
set -eu
REALM=IT.TEST
rm -f /keytabs/*  # a realm of this start only: no key nor ready mark of an earlier one
master=$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')
kdb5_util create -s -r "$REALM" -P "$master" >/dev/null
unset master
for p in HTTP/localhost atlas/localhost mcp-atlas/localhost intruder/localhost; do
  kadmin.local -q "addprinc -randkey $p@$REALM" >/dev/null
done
kadmin.local -q "ktadd -k /keytabs/atlas.keytab HTTP/localhost@$REALM atlas/localhost@$REALM" >/dev/null
kadmin.local -q "ktadd -k /keytabs/mcp.keytab mcp-atlas/localhost@$REALM" >/dev/null
kadmin.local -q "ktadd -k /keytabs/intruder.keytab intruder/localhost@$REALM" >/dev/null
chmod 0444 /keytabs/*.keytab
touch /keytabs/ready
echo "realm $REALM ready"
exec krb5kdc -n
