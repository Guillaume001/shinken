#!/usr/bin/env bash
# E2E orchestrator — runs on the HOST (needs podman + zip).
#
# The container runs systemd as PID 1 (almalinux/9-init image, started
# with --systemd=always): the shinken daemons and Thruk are managed by
# systemctl inside the container, like in production.
#
# Steps:
#   1. build the 7 shinken RPMs in an almalinux:9 container
#      (same recipe as the CI rpm job)
#   2. build the module zips from modules/mod-livestatus and
#      modules/mod-logstore-sqlite
#   3. stage everything into tests/e2e/artifacts/
#   4. build the e2e image (tests/e2e/Containerfile, almalinux/9-init)
#   5. start the container with systemd, run setup.sh then run-tests.sh
#      via podman exec, collect logs in $WORK/logs
#
# Environment:
#   E2E_WORK          work directory (default /tmp/shinken-e2e)
#   E2E_SKIP_RPM_BUILD=1   reuse $E2E_WORK/rpms if present (faster iterations)
#   E2E_KEEP_CONTAINER=1   do not stop/remove the container (debugging)
set -euo pipefail

E2E_DIR=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$E2E_DIR/../.." && pwd)
WORK="${E2E_WORK:-/tmp/shinken-e2e}"
IMAGE="${E2E_IMAGE:-shinken-e2e:el9}"
CONTAINER="${E2E_CONTAINER:-shinken-e2e-run}"

log() { echo "[run-e2e] $*"; }

mkdir -p "$WORK"

# ---------------------------------------------------------- 1. RPMs
if [ "${E2E_SKIP_RPM_BUILD:-0}" = "1" ] && [ -d "$WORK/rpms" ]; then
    log "reusing RPMs from $WORK/rpms (E2E_SKIP_RPM_BUILD=1)"
else
    log "building RPMs in almalinux:9 (this takes a couple of minutes)"
    rm -rf "$WORK/rpms" && mkdir -p "$WORK/rpms"
    cat > "$WORK/build-rpms.sh" <<'EOF'
#!/bin/bash
set -e
PYTHON_PKG=${1:-python3.12}
dnf install -y --allowerasing rpm-build systemd curl ca-certificates "$PYTHON_PKG"
mkdir -p /build/src
tar -C /src --exclude=.git --exclude='.venv*' --exclude=__pycache__ --exclude='*.pyc' \
    --exclude='./build' --exclude='./dist' --exclude='./debian/shinken' -cf - . \
  | tar -C /build/src -xf -
cd /build/src
ci/install-uv.sh
mkdir -p .rpmbuild/SOURCES
packaging/make-source-tarball.sh .rpmbuild/SOURCES
rpmbuild -bb --define "_topdir /build/src/.rpmbuild" packaging/rpm/shinken.spec
mkdir -p /out/rpms
cp .rpmbuild/RPMS/*/*.rpm /out/rpms/
echo "=== BUILD OK ==="
EOF
    podman run --rm \
        -v "$REPO:/src:ro" \
        -v "$WORK:/out:rw" \
        -v "$WORK/build-rpms.sh:/script.sh:ro" \
        almalinux:9 bash /script.sh python3.12 > "$WORK/rpm-build.log" 2>&1 \
        || { log "RPM build FAILED, see $WORK/rpm-build.log"; tail -20 "$WORK/rpm-build.log"; exit 1; }
    log "RPMs built: $(ls "$WORK/rpms" | wc -l) packages"
fi

# ---------------------------------------------------------- 2. module zips
log "building module zips"
rm -rf "$WORK/zips" && mkdir -p "$WORK/zips"
for m in mod-livestatus mod-logstore-sqlite; do
    (cd "$REPO/modules/$m" && zip -qr "$WORK/zips/$m.zip" . \
        -x "*.git*" "*/__pycache__/*" "test/*" "doc/*" ".travis.yml" "requirements*")
done

# ---------------------------------------------------------- 3. stage artifacts
log "staging artifacts into $E2E_DIR/artifacts"
rm -rf "$E2E_DIR/artifacts"
mkdir -p "$E2E_DIR/artifacts/rpms"
cp "$WORK"/rpms/*.rpm "$E2E_DIR/artifacts/rpms/"
cp "$WORK/zips/mod-livestatus.zip" "$E2E_DIR/artifacts/"
cp "$WORK/zips/mod-logstore-sqlite.zip" "$E2E_DIR/artifacts/"

# ---------------------------------------------------------- 4. image
log "building image $IMAGE (almalinux/9-init, systemd as PID 1)"
podman build -t "$IMAGE" -f "$E2E_DIR/Containerfile" "$E2E_DIR"

# ---------------------------------------------------------- 5. run (systemd)
log "starting the e2e container with systemd"
podman rm -f "$CONTAINER" >/dev/null 2>&1 || true
# Logs from a previous run may be owned by the container root (rootless
# podman subuid): clean what we can, the new container overwrites the rest.
rm -rf "$WORK/logs" 2>/dev/null || true
mkdir -p "$WORK/logs"
chmod 777 "$WORK/logs" 2>/dev/null || true
# ping_group_range: in a rootless podman container the netns gets an empty
# ping group range (0 0), so only CAP_NET_RAW holders (root) can open ICMP
# sockets and check_ping fails for the nagios user with "CRITICAL - Could
# not interpret output from ping command". On a bare-metal EL9 host the
# sysctl is 0 2147483647 and unprivileged ping works for everyone. Widen it
# here; the range must fit inside the rootless userns gid map (65536 ids),
# hence 65536 and not 2147483647 (crun rejects the larger range with
# EINVAL). Neither setuid nor file capabilities work in rootless podman.
podman run -d --systemd=always --name "$CONTAINER" \
    -v "$WORK/logs:/logs:rw" \
    --sysctl "net.ipv4.ping_group_range=0 65536" \
    "$IMAGE" > /dev/null

cleanup() {
    if [ "${E2E_KEEP_CONTAINER:-0}" != "1" ]; then
        podman rm -f "$CONTAINER" >/dev/null 2>&1 || true
    else
        log "container $CONTAINER kept running (E2E_KEEP_CONTAINER=1)"
    fi
}
trap cleanup EXIT

log "waiting for systemd to come up"
for i in $(seq 1 30); do
    state=$(podman exec "$CONTAINER" systemctl is-system-running 2>/dev/null || true)
    [ "$state" = "running" ] && break
    sleep 2
done
podman exec "$CONTAINER" systemctl is-system-running

log "running setup.sh (installs + systemctl start)"
if ! podman exec "$CONTAINER" /opt/e2e/setup.sh > "$WORK/logs/setup.out" 2>&1; then
    log "SETUP FAILED — see $WORK/logs/setup.out"
    tail -30 "$WORK/logs/setup.out"
    exit 1
fi

log "running run-tests.sh"
set +e
podman exec "$CONTAINER" /opt/e2e/run-tests.sh
rc=$?
set -e

# Collect the logs from inside the container (also on failure).
podman exec "$CONTAINER" bash -c '
    cp -a /var/log/shinken/. /logs/ 2>/dev/null
    cp -a /var/log/thruk/. /logs/ 2>/dev/null
    cp -a /var/log/httpd/. /logs/httpd/ 2>/dev/null
    journalctl --no-pager -u "shinken-*" -u httpd > /logs/journalctl.log 2>/dev/null
' || true

if [ $rc -eq 0 ]; then
    log "E2E PASSED"
else
    log "E2E FAILED (rc=$rc) — logs in $WORK/logs"
    ls "$WORK/logs" || true
fi
exit $rc
