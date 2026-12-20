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
# Key algorithm selection (security arbitration, "strong algorithms by
# default"):
#   GEN_CERTS_ALGO=auto (default) -> strong elliptic curve (secp384r1,
#                   prime256v1 fallback), portable on every supported OS
#                   (OpenSSL >= 1.1.1: AlmaLinux 8/9/10, Debian 12/13).
#   GEN_CERTS_ALGO=ec           -> same as auto, explicit.
#   GEN_CERTS_ALGO=rsa          -> RSA 3072.
#   GEN_CERTS_ALGO=pqc          -> ML-DSA-65 post-quantum signature,
#                   OPT-IN ONLY, when the local OpenSSL supports it
#                   (OpenSSL >= 3.5). Falls back to EC when unsupported.
#
# PQC is deliberately NOT the "auto" default: ML-DSA certificates are not
# recognized by older OpenSSL versions and clients (stock AlmaLinux 8 =
# OpenSSL 1.1.1, AlmaLinux 9 = OpenSSL 3.0.x/3.2.x), so defaulting to PQC
# on a newer host would break TLS handshakes with older peers in
# mixed-version fleets. Opt in knowingly with GEN_CERTS_ALGO=pqc on
# homogeneous fleets only. ML-KEM key exchange is not wired: the python
# ssl module does not expose TLS group configuration portably.
#
# The script never fails an install because of algorithms: it picks the
# strongest available algorithm, logs its choice on stderr, and falls
# back to RSA 3072 if a key generation attempt fails.
#
# No-op when openssl is unavailable: the installation must not fail
# because of certificate generation.

set -u

# Audit finding C-3: create every file with owner-only permissions from
# the start. Without this, openssl creates the private keys with the
# process umask (typically 022 -> 0644, world-readable): server.key is
# written directly in $CERTS_DIR and the chmod 600 only happened at the
# very end of the script, so the key was world-readable during the whole
# generation -- and stayed that way on every early-exit path below.
# Public certificates are explicitly chmod 644 at the end.
umask 077

CERTS_DIR=/etc/shinken/certs
GEN_CERTS_ALGO="${GEN_CERTS_ALGO:-auto}"

log() { echo "gen-certs.sh: $*" >&2; }

# Already present: keep whatever is there (admin certificates).
if [ -f "$CERTS_DIR/server.key" ] && [ -f "$CERTS_DIR/server.cert" ] && [ -f "$CERTS_DIR/ca.pem" ]; then
    exit 0
fi

if ! command -v openssl >/dev/null 2>&1; then
    log "openssl not found, skipping certificate generation"
    exit 0
fi

mkdir -p "$CERTS_DIR/private"
chmod 700 "$CERTS_DIR/private"

have_curve() {
    openssl ecparam -list_curves 2>/dev/null | grep -q "^ *$1 "
}

# Select the openssl -newkey arguments for the requested algorithm.
select_keygen() {
    case "$GEN_CERTS_ALGO" in
        rsa)
            echo "rsa:3072"
            return
            ;;
        pqc)
            # Post-quantum signature (ML-DSA, standardized in OpenSSL 3.5).
            # Opt-in only: not recognized by older OpenSSL/clients.
            if openssl list -signature-algorithms 2>/dev/null | grep -qi 'ML-DSA-65'; then
                echo "ml-dsa-65"
                return
            fi
            log "GEN_CERTS_ALGO=pqc requested but ML-DSA-65 is not supported by $(openssl version 2>/dev/null); falling back to EC"
            # Fall through to the shared EC curve selection below: a bare
            # "-newkey ec" without -pkeyopt fails on OpenSSL 3.0 (no default
            # curve), which used to silently degrade the fallback to RSA.
            ;;
        ec|auto)
            ;;
        *)
            log "unknown GEN_CERTS_ALGO='$GEN_CERTS_ALGO', using auto"
            ;;
    esac
    # auto/ec: strongest portable elliptic curve.
    if have_curve secp384r1; then
        echo "ec -pkeyopt ec_paramgen_curve:secp384r1"
    elif have_curve prime256v1; then
        echo "ec -pkeyopt ec_paramgen_curve:prime256v1"
    else
        echo "rsa:3072"
    fi
}

KEYGEN=$(select_keygen)
log "using key algorithm: $KEYGEN (GEN_CERTS_ALGO=$GEN_CERTS_ALGO, $(openssl version 2>/dev/null))"

gen_selfsigned_ca() {
    # $1 = openssl -newkey arguments
    # Extensions required by strict X.509 verification (python >= 3.13
    # enables VERIFY_X509_STRICT by default): a CA certificate MUST carry
    # basicConstraints CA:TRUE and keyUsage keyCertSign.
    openssl req -x509 -newkey $1 -nodes -days 3650 \
        -subj "/CN=Shinken local CA" \
        -addext "basicConstraints=critical,CA:TRUE" \
        -addext "keyUsage=critical,keyCertSign,cRLSign" \
        -addext "subjectKeyIdentifier=hash" \
        -keyout "$CERTS_DIR/private/cakey.pem" \
        -out "$CERTS_DIR/ca.pem" 2>/dev/null
    rc=$?
    # Lock the private key immediately (audit C-3): never leave it with
    # creation-time permissions, even for a moment. Preserve the openssl
    # exit status for the callers' fallback logic.
    chmod 600 "$CERTS_DIR/private/cakey.pem" 2>/dev/null
    return $rc
}

gen_server_csr() {
    # $1 = openssl -newkey arguments
    openssl req -new -newkey $1 -nodes \
        -subj "/CN=$HOSTNAME" \
        -keyout "$CERTS_DIR/server.key" \
        -out "$CERTS_DIR/server-req.pem" 2>/dev/null
    rc=$?
    # Lock the private key immediately (audit C-3), preserving the
    # openssl exit status.
    chmod 600 "$CERTS_DIR/server.key" 2>/dev/null
    return $rc
}

# Local CA (self-signed, 10 years).
# Hostname used in the certificate subject CN and SAN. The X.509
# commonName is limited to 64 characters (ub-common-name): a long FQDN
# (observed on cloud CI runners) makes `openssl req -subj "/CN=..."`
# fail with "string too long: maxsize=64". The RSA fallback uses the
# same -subj and fails identically, and the script exits 0 by design
# ("never fail an install"), which used to leave NO server certificate
# at all, silently. Fall back to the short hostname (the kernel
# guarantees HOST_NAME_MAX = 64) and then to "localhost".
HOSTNAME=$(hostname -f 2>/dev/null || hostname 2>/dev/null || echo localhost)
if [ "${#HOSTNAME}" -gt 64 ]; then
    SHORT_HOSTNAME=$(hostname 2>/dev/null || echo localhost)
    if [ -n "$SHORT_HOSTNAME" ] && [ "${#SHORT_HOSTNAME}" -le 64 ]; then
        log "FQDN '$HOSTNAME' exceeds the 64-character CN limit, using short hostname '$SHORT_HOSTNAME' in the certificate"
        HOSTNAME=$SHORT_HOSTNAME
    else
        log "hostname exceeds the 64-character CN limit, using 'localhost' in the certificate"
        HOSTNAME=localhost
    fi
fi
if ! gen_selfsigned_ca "$KEYGEN"; then
    log "CA key generation with '$KEYGEN' failed, falling back to rsa:3072"
    KEYGEN="rsa:3072"
    if ! gen_selfsigned_ca "$KEYGEN"; then
        log "ERROR: CA generation failed even with rsa:3072 -- no certificate generated"
        exit 0
    fi
fi

# Server key and certificate signing request.
if ! gen_server_csr "$KEYGEN"; then
    log "server key generation with '$KEYGEN' failed, falling back to rsa:3072"
    KEYGEN="rsa:3072"
    if ! gen_server_csr "$KEYGEN"; then
        log "ERROR: server key generation failed even with rsa:3072 -- no server certificate generated"
        exit 0
    fi
fi

# Sign the server certificate with the local CA.
# Extensions via -extfile (portable: `openssl x509 -addext` does not exist
# on OpenSSL 1.1.1 / AlmaLinux 8). The subjectAltName covers the common
# inter-daemon targets (localhost, this host, loopback IP) so that client
# hostname verification succeeds; admins with other names must issue their
# own certificates with matching SANs.
EXTFILE="$CERTS_DIR/.server-extensions.cnf"
cat > "$EXTFILE" <<EOF
[server_ext]
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid,issuer
subjectAltName=DNS:localhost,DNS:$HOSTNAME,IP:127.0.0.1
EOF
if ! openssl x509 -req -days 3650 \
    -in "$CERTS_DIR/server-req.pem" \
    -CA "$CERTS_DIR/ca.pem" \
    -CAkey "$CERTS_DIR/private/cakey.pem" \
    -CAcreateserial \
    -extfile "$EXTFILE" -extensions server_ext \
    -out "$CERTS_DIR/server.cert" 2>/dev/null; then
    log "ERROR: server certificate signing failed -- no server certificate generated"
    exit 0
fi

rm -f "$CERTS_DIR/server-req.pem" "$EXTFILE"

# Private keys are readable by their owner only; the daemons run as nagios.
chmod 600 "$CERTS_DIR/server.key" "$CERTS_DIR/private/cakey.pem"
chmod 644 "$CERTS_DIR/ca.pem" "$CERTS_DIR/server.cert"
chown -R nagios:nagios "$CERTS_DIR" 2>/dev/null || true

log "certificates generated in $CERTS_DIR (algorithm: $KEYGEN)"
exit 0
