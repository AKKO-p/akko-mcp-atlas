#!/bin/sh
# A throwaway certificate authority for the integration run: Keycloak's server certificate, so
# that the servers read the JWKS and exchange tokens over https, checked against this CA. The CA
# key is deleted once everything is signed.
set -eu
cd "${CERTS_DIR:-/certs}"
if [ -s ca.crt ]; then echo "certificates already present"; exit 0; fi

openssl req -x509 -newkey rsa:2048 -nodes -days 30 -sha256 \
  -subj "/CN=akko-mcp-atlas integration CA" -keyout ca.key -out ca.crt \
  -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign,cRLSign"

sign() { # name, extendedKeyUsage, subjectAltName
  openssl req -newkey rsa:2048 -nodes -sha256 -subj "/CN=$1" -keyout "$1.key" -out "$1.csr"
  {
    echo "basicConstraints=critical,CA:FALSE"
    echo "keyUsage=critical,digitalSignature,keyEncipherment"
    echo "extendedKeyUsage=$2"
    echo "subjectAltName=$3"
  } > "$1.ext"
  openssl x509 -req -in "$1.csr" -CA ca.crt -CAkey ca.key -CAcreateserial -days 30 -sha256 \
    -extfile "$1.ext" -out "$1.crt"
  rm -f "$1.csr" "$1.ext"
}
sign keycloak serverAuth "DNS:keycloak,DNS:localhost"
rm -f ca.key ca.srl

# Keycloak runs as uid 1000; the MCP servers (uid 10001) read only the CA certificate.
if [ "$(id -u)" = 0 ]; then
  chown 1000:1000 keycloak.key keycloak.crt
fi
chmod 0400 keycloak.key
chmod 0444 ca.crt keycloak.crt
echo "integration certificates created"
