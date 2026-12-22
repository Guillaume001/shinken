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
#   2. clone the module sources from their GitHub repositories
#      (python3 branch) and build the module zips
#   3. stage everything into tests/e2e/artifacts/
#   4. build the e2e image (tests/e2e/Containerfile, almalinux/9-init)
#   5. start the container with systemd, run setup.sh then run-tests.sh
#      via podman exec, collect logs in $WORK/logs
#
# Environment:
#   E2E_WORK          work directory (default /tmp/shinken-e2e)
#   E2E_SKIP_RPM_BUILD=1   reuse $E2E_WORK/rpms if present (faster iterations)
#   E2E_KEEP_CONTAINER=1   do not stop/remove the container (debugging)
#   PODMAN_SUDO       how to invoke podman:
#                       0     rootless: plain `podman` (default on a dev
#                             machine)
#                       1     rootful: `sudo podman` (CI runners such as
#                             GitHub-hosted ubuntu-latest, where rootless
#                             podman is unreliable with systemd containers:
#                             no cgroup delegation, no user dbus session)
#                       auto  (default) rootless if `podman info` works,
#                             else sudo when passwordless sudo exists
#                     In rootful mode the containers write root-owned files
#                     into $WORK: the script sudo-rm/chmods them so re-runs
#                     and log collection (CI upload-artifact runs as the
#                     runner user) keep working.
#   MOD_LIVESTATUS_REPO      module source repository
#                             (default https://github.com/Guillaume001/mod-livestatus)
#   MOD_LOGSTORE_SQLITE_REPO module source repository
#                             (default https://github.com/Guillaume001/mod-logstore-sqlite)
#   MODULES_REF              branch/tag to clone for both modules
#                             (default python3)
#                             The modules are cloned from GitHub so the e2e
#                             stack tests exactly what is published; point
#                             these at a local path or another ref to test
#                             unpushed work. Requires git on the host.
set -euo pipefail

E2E_DIR=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$E2E_DIR/../.." && pwd)
WORK="${E2E_WORK:-/tmp/shinken-e2e}"
IMAGE="${E2E_IMAGE:-shinken-e2e:el9}"
CONTAINER="${E2E_CONTAINER:-shinken-e2e-run}"
MOD_LIVESTATUS_REPO="${MOD_LIVESTATUS_REPO:-https://github.com/Guillaume001/mod-livestatus}"
MOD_LOGSTORE_SQLITE_REPO="${MOD_LOGSTORE_SQLITE_REPO:-https://github.com/Guillaume001/mod-logstore-sqlite}"
MODULES_REF="${MODULES_REF:-python3}"

log() { echo "[run-e2e] $*"; }

# ---------------------------------------------------------- podman mode
PODMAN_SUDO="${PODMAN_SUDO:-auto}"
case "$PODMAN_SUDO" in
    1|true|yes) SUDO="sudo" ;;
    0|false|no) SUDO="" ;;
    auto)
        if podman info >/dev/null 2>&1; then
            SUDO=""
        elif command -v sudo >/dev/null 2>&1 && sudo -n true 2>/dev/null; then
            SUDO="sudo"
            log "rootless podman unavailable, using rootful (sudo podman)"
        else
            SUDO=""
        fi
        ;;
    *) log "invalid PODMAN_SUDO='$PODMAN_SUDO' (expected 0, 1 or auto)"; exit 1 ;;
esac
if [ -n "$SUDO" ]; then
    PODMAN=(sudo podman)
    log "podman mode: rootful (sudo podman)"
else
    PODMAN=(podman)
    log "podman mode: rootless"
fi
# Host-side file operations on files a rootful container may have written
# as root into $WORK (re-run cleanup, log permissions for CI artifacts).
run_as_root() { if [ -n "$SUDO" ]; then sudo "$@"; else "$@"; fi; }

mkdir -p "$WORK"

# ---------------------------------------------------------- 1. RPMs
if [ "${E2E_SKIP_RPM_BUILD:-0}" = "1" ] && [ -d "$WORK/rpms" ]; then
    log "reusing RPMs from $WORK/rpms (E2E_SKIP_RPM_BUILD=1)"
else
    log "building RPMs in almalinux:9 (this takes a couple of minutes)"
    run_as_root rm -rf "$WORK/rpms" && mkdir -p "$WORK/rpms"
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
    "${PODMAN[@]}" run --rm \
        -v "$REPO:/src:ro" \
        -v "$WORK:/out:rw" \
        -v "$WORK/build-rpms.sh:/script.sh:ro" \
        docker.io/library/almalinux:9 bash /script.sh python3.12 > "$WORK/rpm-build.log" 2>&1 \
        || { log "RPM build FAILED, see $WORK/rpm-build.log"; tail -20 "$WORK/rpm-build.log"; exit 1; }
    # The build container writes as root: make the RPMs readable by the
    # invoking user (rootful mode) before staging them.
    run_as_root chmod -R a+rX "$WORK/rpms" 2>/dev/null || true
    log "RPMs built: $(ls "$WORK/rpms" | wc -l) packages"
fi

# ---------------------------------------------------------- 2. module zips
# The module sources are cloned from their GitHub repositories (see
# MOD_*_REPO / MODULES_REF above) so the e2e stack tests exactly what is
# published, instead of the local modules/ copies of the core checkout.
log "cloning module sources (ref: $MODULES_REF)"
rm -rf "$WORK/zips" "$WORK/modules" && mkdir -p "$WORK/zips" "$WORK/modules"
clone_module () {
    local name="$1" repo="$2"
    log "cloning $name from $repo (ref $MODULES_REF)"
    git clone --depth 1 --branch "$MODULES_REF" "$repo" "$WORK/modules/$name"
    (cd "$WORK/modules/$name" && zip -qr "$WORK/zips/$name.zip" . \
        -x ".git/*" "*.git*" "*/__pycache__/*" "test/*" "doc/*" ".travis.yml" "requirements*")
}
clone_module mod-livestatus "$MOD_LIVESTATUS_REPO"
clone_module mod-logstore-sqlite "$MOD_LOGSTORE_SQLITE_REPO"

# ---------------------------------------------------------- 3. stage artifacts
log "staging artifacts into $E2E_DIR/artifacts"
rm -rf "$E2E_DIR/artifacts"
mkdir -p "$E2E_DIR/artifacts/rpms"
cp "$WORK"/rpms/*.rpm "$E2E_DIR/artifacts/rpms/"
cp "$WORK/zips/mod-livestatus.zip" "$E2E_DIR/artifacts/"
cp "$WORK/zips/mod-logstore-sqlite.zip" "$E2E_DIR/artifacts/"

# ---------------------------------------------------------- 4. image
log "building image $IMAGE (almalinux/9-init, systemd as PID 1)"
"${PODMAN[@]}" build -t "$IMAGE" -f "$E2E_DIR/Containerfile" "$E2E_DIR"

# ---------------------------------------------------------- 5. run (systemd)
log "starting the e2e container with systemd"
"${PODMAN[@]}" rm -f "$CONTAINER" >/dev/null 2>&1 || true
# Logs from a previous run may be owned by the container root (rootful
# podman, or rootless subuid mapping): clean what we can, the new
# container overwrites the rest.
run_as_root rm -rf "$WORK/logs" 2>/dev/null || true
mkdir -p "$WORK/logs"
chmod 777 "$WORK/logs" 2>/dev/null || true
# ping_group_range: in a fresh container netns the range is empty (1 0),
# so only CAP_NET_RAW holders (root) can open ICMP sockets and check_ping
# fails for the nagios user with "CRITICAL - Could not interpret output
# from ping command". On a bare-metal EL9 host the sysctl is
# 0 2147483647 and unprivileged ping works for everyone. Widen it here.
# The range must also fit inside the rootless userns gid map (65536 ids),
# hence 65536 and not 2147483647 (crun rejects the larger range with
# EINVAL in rootless mode); 65536 covers every gid of the AlmaLinux
# container in both rootless and rootful modes. Neither setuid nor file
# capabilities work in rootless podman.
"${PODMAN[@]}" run -d --systemd=always --name "$CONTAINER" \
    -v "$WORK/logs:/logs:rw" \
    --sysctl "net.ipv4.ping_group_range=0 65536" \
    "$IMAGE" > /dev/null

cleanup() {
    if [ "${E2E_KEEP_CONTAINER:-0}" != "1" ]; then
        "${PODMAN[@]}" rm -f "$CONTAINER" >/dev/null 2>&1 || true
    else
        log "container $CONTAINER kept running (E2E_KEEP_CONTAINER=1)"
    fi
}
trap cleanup EXIT

log "waiting for systemd to come up"
for i in $(seq 1 30); do
    state=$("${PODMAN[@]}" exec "$CONTAINER" systemctl is-system-running 2>/dev/null || true)
    [ "$state" = "running" ] && break
    sleep 2
done
"${PODMAN[@]}" exec "$CONTAINER" systemctl is-system-running

log "running setup.sh (installs + systemctl start)"
if ! "${PODMAN[@]}" exec "$CONTAINER" /opt/e2e/setup.sh > "$WORK/logs/setup.out" 2>&1; then
    log "SETUP FAILED — see $WORK/logs/setup.out"
    tail -30 "$WORK/logs/setup.out"
    exit 1
fi

log "running run-tests.sh"
set +e
"${PODMAN[@]}" exec "$CONTAINER" /opt/e2e/run-tests.sh
rc=$?
set -e

# Collect the logs from inside the container (also on failure).
"${PODMAN[@]}" exec "$CONTAINER" bash -c '
    cp -a /var/log/shinken/. /logs/ 2>/dev/null
    cp -a /var/log/thruk/. /logs/ 2>/dev/null
    cp -a /var/log/httpd/. /logs/httpd/ 2>/dev/null
    journalctl --no-pager -u "shinken-*" -u httpd > /logs/journalctl.log 2>/dev/null
' || true

# With rootful podman the container wrote the logs as root: make them
# readable by the invoking user so CI upload-artifact (which runs as the
# runner user) can collect them, and so a re-run can clean $WORK.
run_as_root chmod -R a+rX "$WORK" 2>/dev/null || true

if [ $rc -eq 0 ]; then
    log "E2E PASSED"
else
    log "E2E FAILED (rc=$rc) — logs in $WORK/logs"
    ls "$WORK/logs" || true
fi
exit $rc
