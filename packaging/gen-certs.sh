#!/bin/sh
# Generate a self-signed CA and server certificate for Shinken SSL.
#
# Installed by the shinken common package and called from the package
# post-installation scriptlet (debian/postinst, rpm %post). It only
# generates certificates when they are missing: existing certificates
# (for example an admin's own CA) are never overwritten.
#
# SSL is disabled by default in the shipped configuration (use_ssl=0);
# these certificates let an admin enable it without sharing the demo
# certificates that used to be shipped in the package.
#
# No-op when openssl is unavailable: the installation must not fail
# because of certificate generation.

set -u

CERTS_DIR=/etc/shinken/certs

# Already present: keep whatever is there (admin certificates).
if [ -f "$CERTS_DIR/server.key" ] && [ -f "$CERTS_DIR/server.cert" ] && [ -f "$CERTS_DIR/ca.pem" ]; then
    exit 0
fi

if ! command -v openssl >/dev/null 2>&1; then
    echo "gen-certs.sh: openssl not found, skipping certificate generation" >&2
    exit 0
fi

mkdir -p "$CERTS_DIR/private"
chmod 700 "$CERTS_DIR/private"

# Local CA (self-signed, 10 years).
openssl req -x509 -newkey rsa:2048 -nodes -days 3650 \
    -subj "/CN=Shinken local CA" \
    -keyout "$CERTS_DIR/private/cakey.pem" \
    -out "$CERTS_DIR/ca.pem" 2>/dev/null || exit 0

# Server key and certificate signing request.
HOSTNAME=$(hostname -f 2>/dev/null || hostname 2>/dev/null || echo localhost)
openssl req -newkey rsa:2048 -nodes \
    -subj "/CN=$HOSTNAME" \
    -keyout "$CERTS_DIR/server.key" \
    -out "$CERTS_DIR/server-req.pem" 2>/dev/null || exit 0

# Sign the server certificate with the local CA.
openssl x509 -req -days 3650 \
    -in "$CERTS_DIR/server-req.pem" \
    -CA "$CERTS_DIR/ca.pem" \
    -CAkey "$CERTS_DIR/private/cakey.pem" \
    -CAcreateserial \
    -out "$CERTS_DIR/server.cert" 2>/dev/null || exit 0

rm -f "$CERTS_DIR/server-req.pem"

# Private keys are readable by their owner only; the daemons run as nagios.
chmod 600 "$CERTS_DIR/server.key" "$CERTS_DIR/private/cakey.pem"
chmod 644 "$CERTS_DIR/ca.pem" "$CERTS_DIR/server.cert"
chown -R nagios:nagios "$CERTS_DIR" 2>/dev/null || true

exit 0
