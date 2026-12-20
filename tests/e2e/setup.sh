#!/usr/bin/env bash
# E2E setup — runs INSIDE the e2e container (as root, systemd is PID 1).
#
# Installs the shinken RPMs, the livestatus/logstore-sqlite modules via
# the shinken CLI, Thruk behind Apache httpd, drops the E2E hosts/services
# config, and starts everything **through systemd** (systemctl), like in
# production:
#   - the 6 shinken daemons via their shipped units (shinken-*.service)
#   - Thruk via Apache httpd (shipped httpd unit + the /etc/httpd/conf.d/
#     thruk.conf shipped by the thruk-base RPM, mod_fcgid gateway)
#
# Artifacts (built by run-e2e.sh, see README.md):
#   /opt/e2e/artifacts/rpms/*.rpm          the 7 shinken RPMs
#   /opt/e2e/artifacts/mod-livestatus.zip  module zip
#   /opt/e2e/artifacts/mod-logstore-sqlite.zip
#
# Environment overrides:
#   THRUK_VERSION / THRUK_BUILD / THRUK_BASE_URL  pin the Thruk RPMs
#   E2E_LOG_DIR     where to copy the logs at the end (default /logs)
set -euo pipefail

E2E_DIR=/opt/e2e
ARTIFACTS="$E2E_DIR/artifacts"
LOG_DIR="${E2E_LOG_DIR:-/logs}"
THRUK_VERSION="${THRUK_VERSION:-3.34}"
THRUK_BUILD="${THRUK_BUILD:-14856.1}"
THRUK_BASE_URL="${THRUK_BASE_URL:-https://download.thruk.org/pkg/v${THRUK_VERSION}/rhel9/x86_64}"
SHINKEN_UNITS="shinken-arbiter shinken-scheduler shinken-poller shinken-broker shinken-receiver shinken-reactionner"

log() { echo "[setup] $*"; }

# Always hand the logs back to the host, even on failure.
collect_logs() {
    mkdir -p "$LOG_DIR"
    cp -a /var/log/shinken/. "$LOG_DIR/" 2>/dev/null || true
    cp -a /var/log/thruk/. "$LOG_DIR/" 2>/dev/null || true
    cp -a /var/log/httpd/. "$LOG_DIR/httpd/" 2>/dev/null || true
    journalctl --no-pager -u 'shinken-*' -u httpd > "$LOG_DIR/journalctl.log" 2>/dev/null || true
    cp -a /tmp/e2e-setup.log "$LOG_DIR/setup.log" 2>/dev/null || true
}
trap collect_logs EXIT

log "=== 0. systemd is PID 1 ==="
systemctl is-system-running

log "=== 1. repos: EPEL + CRB ==="
# EPEL: nagios-plugins-all (Required by shinken-poller) and the Thruk
# perl deps. CRB: some of those perl deps live there. Both are required
# BEFORE installing the shinken RPMs.
dnf install -y --allowerasing curl ca-certificates epel-release dnf-plugins-core procps
dnf config-manager --set-enabled crb

log "=== 2. shinken RPMs (poller pulls nagios-plugins-all) ==="
dnf install -y "$ARTIFACTS"/rpms/*.rpm

log "=== 3. runtime dir (tmpfiles.d, as at boot) ==="
systemd-tmpfiles --create /usr/lib/tmpfiles.d/shinken.conf

log "=== 4. E2E config: commands + hosts + services + groups + templates ==="
# Stage every E2E config subdirectory into the matching /etc/shinken
# directory (the packaged shinken.cfg declares a cfg_dir for each of
# them). New subdirectories (templates, timeperiods, hostgroups,
# servicegroups, contacts, contactgroups, dependencies, escalations)
# are picked up automatically -- listing them explicitly here had
# drifted out of sync with conf/ and broke the config pre-flight.
for d in "$E2E_DIR"/conf/*/; do
    name=$(basename "$d")
    [ -d "/etc/shinken/$name" ] || { log "WARNING: no /etc/shinken/$name, skipping conf/$name"; continue; }
    for f in "$d"*.cfg; do
        [ -e "$f" ] || continue   # empty glob
        cp "$f" "/etc/shinken/$name/"
    done
    log "staged conf/$name -> /etc/shinken/$name"
done
# The packaged check_host_alive uses check_ping, which needs raw-socket
# privileges a container usually does not have (host would stay DOWN and
# spam notifications). Point it at check_dummy so every host is UP and
# the logs stay clean. E2E-only tweak.
sed -i 's|^\( *command_line\).*|\1 $NAGIOSPLUGINSDIR$/check_dummy 0 "E2E host alive OK"|' \
    /etc/shinken/commands/check_host_alive.cfg
# The packaged broker-master.cfg declares an empty `modules` list ("Default:
# None"), so the broker would load nothing and livestatus would never
# listen on 50000. Declare livestatus (logstore-sqlite is loaded by
# livestatus itself as its sub-module, as in the reference deployment).
sed -i 's|^\([[:space:]]*\)modules[[:space:]]*$|\1modules livestatus|' \
    /etc/shinken/brokers/broker-master.cfg
grep -q 'modules livestatus' /etc/shinken/brokers/broker-master.cfg \
    || { log "FAILED to declare the livestatus module on the broker"; exit 1; }

log "=== 5. modules via the shinken CLI (reads modules_dir from the config) ==="
# Done BEFORE the config pre-flight: the broker now declares
# `modules livestatus`, and the arbiter check requires the module
# definition (/etc/shinken/modules/livestatus.cfg) to exist already.
/usr/bin/shinken install --local "$ARTIFACTS/mod-livestatus.zip" --force
/usr/bin/shinken install --local "$ARTIFACTS/mod-logstore-sqlite.zip" --force

# E2E livestatus module settings, written AFTER the install (which
# ships the secured defaults). The packaged defaults refuse the COMMAND
# lines run-tests.sh relies on for the force-check assertions:
# allow_commands defaults to 0 and enforce_command_authorization (core,
# default 1) fails closed on the 'anonymous' author. Enable commands
# from localhost only, and attribute them to the 'operator' contact
# (can_submit_commands=1, see conf/contacts/) through
# default_command_author -- which also exercises that option end to
# end. require_authuser stays 0 (the assertions send no AuthUser header,
# like Thruk does).
cat > /etc/shinken/modules/livestatus.cfg <<'EOF'
define module {
    module_name             livestatus
    module_type             livestatus
    host                    127.0.0.1
    port                    50000
    modules                 logstore-sqlite
    allow_commands          1
    allowed_hosts           127.0.0.1
    default_command_author  operator
    require_authuser        0
}
EOF

log "=== 6. config pre-flight check ==="
/usr/bin/shinken-arbiter -v -c /etc/shinken/shinken.cfg > /tmp/e2e-config-check.log 2>&1 \
    || { log "CONFIG INVALID:"; tail -20 /tmp/e2e-config-check.log; exit 1; }
log "config OK"

log "=== 7. Thruk (derriere Apache httpd) ==="
# Thruk is not in EPEL/standard repos: official RPMs from download.thruk.org.
# 4 packages: libthruk + thruk-base (bundled perl libs) + plugin-reporting + thruk.
# Thruk is served by Apache httpd through the /etc/httpd/conf.d/thruk.conf
# shipped by thruk-base (mod_fcgid gateway to thruk_fastcgi.pl): httpd is
# the systemd unit, no dedicated thruk unit.
mkdir -p /tmp/thruk-rpms
for p in "libthruk-3.30-0" "thruk-base-${THRUK_VERSION}-${THRUK_BUILD}" \
         "thruk-plugin-reporting-${THRUK_VERSION}-${THRUK_BUILD}" "thruk-${THRUK_VERSION}-${THRUK_BUILD}"; do
    curl -sSL -o "/tmp/thruk-rpms/$p.rpm" "$THRUK_BASE_URL/$p.rhel9.x86_64.rpm"
done
dnf install -y /tmp/thruk-rpms/*.rpm
dnf install -y httpd mod_fcgid

# Thruk runtime dirs (the package expects them to exist and be owned by
# the web server user — apache on EL).
mkdir -p /usr/share/thruk/var /var/lib/thruk /var/log/thruk
chown -R apache:apache /usr/share/thruk/var /var/lib/thruk /var/log/thruk

# Local config. NOTE: the file is thruk_local.conf (not .cfg), read from
# $THRUK_CONFIG. cgi.cfg must be given as an absolute path (the config key
# is literally "cgi.cfg").
# Thruk 3.34 specifics (verified against the shipped Config.pm/Context.pm):
#  - the legacy flat "backend = tcp://..." directive is NOT converted into
#    runtime backends; backends must be declared as a <Component
#    Thruk::Backend> block with <peer> entries (see the commented examples
#    at the end of the shipped /etc/thruk/thruk.conf).
#  - authentication requires a username: with no cookie/REMOTE_USER the
#    user falls back to "default_user_name", otherwise every page returns
#    403 "You are not authorized" (Context.pm _request_username).
#  - use_authentication = 0 disables the per-object auth filters; the
#    authorized_for_* = * lists grant visibility to the default user.
cat > /etc/thruk/thruk_local.conf <<EOF
use_authentication = 0
default_user_name = thrukadmin
authorized_for_admin = *
authorized_for_system_information = *
authorized_for_configuration_information = *
authorized_for_system_commands = *
authorized_for_all_services = *
authorized_for_all_hosts = *
authorized_for_all_service_commands = *
authorized_for_all_host_commands = *
authorized_for_public_bookmarks = *
authorized_for_broadcasts = *
authorized_for_reports = *
authorized_for_business_processes = *
authorized_for_panorama_view_media_manager = *
authorized_for_read_only = *
cgi.cfg = /etc/thruk/cgi.cfg

<Component Thruk::Backend>
    <peer>
        name   = Shinken-E2E
        type   = livestatus
        <options>
            peer = 127.0.0.1:50000
        </options>
    </peer>
</Component>
EOF
chown apache:apache /etc/thruk/thruk_local.conf

# Apache basic auth in front of Thruk (shipped /etc/httpd/conf.d/thruk.conf
# has "Require valid-user" with AuthUserFile /etc/thruk/htpasswd). Set a
# known password for the shipped thrukadmin account; the tests authenticate
# with thrukadmin:thrukadmin. REMOTE_USER is forwarded to Thruk, which
# authenticates the user through its "basic auth" source.
htpasswd -sb /etc/thruk/htpasswd thrukadmin thrukadmin
# Suppress the FQDN warning in the logs.
echo "ServerName localhost" > /etc/httpd/conf.d/servername.conf

log "=== 8. enable + start everything through systemd ==="
# Enable the shipped shinken units (so is-enabled passes in the tests)
# and start them in the validated order: arbiter first (dispatches the
# config), then scheduler+poller, then broker+receiver+reactionner.
# httpd (which serves Thruk under /thruk) is started last.
systemctl enable $SHINKEN_UNITS httpd
systemctl start shinken-arbiter
sleep 3
systemctl start shinken-scheduler shinken-poller
sleep 3
systemctl start shinken-broker shinken-receiver shinken-reactionner
systemctl start httpd

log "=== 9. wait for livestatus (port 50000) and httpd (port 80) ==="
for i in $(seq 1 30); do
    if (exec 3>/dev/tcp/127.0.0.1/50000) 2>/dev/null; then break; fi
    sleep 2
done
for i in $(seq 1 15); do
    if (exec 3>/dev/tcp/127.0.0.1/80) 2>/dev/null; then break; fi
    sleep 2
done
# Let the arbiter finish the first dispatch and the broker load modules.
sleep 15

# Timestamp used by run-tests.sh to scan only post-startup log lines.
date +%s > /run/shinken/e2e-start-ts

log "=== setup done ==="
systemctl list-units 'shinken-*' httpd --no-legend --no-pager || true
