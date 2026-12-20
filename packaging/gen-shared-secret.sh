#!/bin/sh
# Generate the inter-daemon shared secret for Shinken HTTP authentication.
#
# Installed by the shinken common package and called from the package
# post-installation scriptlet (debian/postinst, rpm %post). It only
# generates the secret when it is missing: an existing secret (for
# example one deployed by the admin's configuration management) is never
# overwritten.
#
# All daemons of a Shinken deployment authenticate each other with this
# token (X-Shinken-Token HTTP header). Every host running Shinken daemons
# must share the SAME token: copy /etc/shinken/shared_secret to the other
# hosts (configuration management) instead of letting each host generate
# its own.
#
# No-op when openssl is unavailable: the installation must not fail
# because of secret generation (the daemons will run fail-closed until
# the file exists).

set -u

SECRET_FILE=/etc/shinken/shared_secret

# Already present: keep whatever is there (admin deployed secret).
if [ -f "$SECRET_FILE" ]; then
    exit 0
fi

mkdir -p /etc/shinken

if command -v openssl >/dev/null 2>&1; then
    TOKEN=$(openssl rand -hex 32)
else
    # Fallback without openssl: /dev/urandom.
    TOKEN=$(od -An -N32 -tx1 /dev/urandom 2>/dev/null | tr -d ' \n')
fi

if [ -z "$TOKEN" ]; then
    echo "gen-shared-secret.sh: could not generate a token, skipping" >&2
    exit 0
fi

# Create with restricted permissions from the start (no window where the
# secret is world-readable). Daemons run as nagios and only need read.
umask 027
echo "$TOKEN" > "$SECRET_FILE"
chmod 0640 "$SECRET_FILE"
chown root:nagios "$SECRET_FILE" 2>/dev/null || chown nagios:nagios "$SECRET_FILE" 2>/dev/null || true

exit 0
