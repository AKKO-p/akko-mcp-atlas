# A throwaway MIT Kerberos KDC for the impersonation checks (integration/kerberos).
FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      krb5-kdc=1.21.3-5+deb13u2 krb5-admin-server=1.21.3-5+deb13u2 \
 && rm -rf /var/lib/apt/lists/*
COPY kdc.sh /usr/local/bin/kdc.sh
ENTRYPOINT ["/bin/sh", "/usr/local/bin/kdc.sh"]
