#!/usr/bin/env bash
# Shinken package staging.
#
# Stages a complete Shinken installation into a build root. Used by
# both the RPM spec (packaging/rpm/shinken.spec) and the Debian rules
# (debian/rules) so both package families share exactly the same
# content:
#
#   <buildroot>/usr/lib/shinken/venv/     virtualenv built on the
#                                        TARGET's system Python, with
#                                        shinken and its locked
#                                        dependencies installed into it
#   <buildroot>/var/lib/shinken/modules/  module directory (README only,
#                                        dummy modules are not shipped)
#   <buildroot>/usr/lib/shinken/libexec/  plugins shipped with shinken
#   <buildroot>/usr/bin/shinken-*         symlinks into the venv
#   <buildroot>/etc/shinken/              configuration (templates rendered)
#   <buildroot><unitdir>/shinken-*.service systemd units
#   <buildroot>/usr/lib/tmpfiles.d/       /run/shinken creation
#   <buildroot>/etc/logrotate.d/shinken   log rotation
#   <buildroot>/usr/share/man/man8/       daemon man pages (gzipped)
#   <buildroot>/var/lib/shinken/          work directory
#   <buildroot>/var/log/shinken/          log directory
#
# Rationale for using the target's system Python: every supported
# target now provides Python >= 3.12 natively (AlmaLinux 8.10/9 via
# AppStream python3.12, AlmaLinux 10 as platform Python, Debian 13
# with Python 3.13), so the packages depend on the distribution
# Python instead of bundling a CPython runtime. Only the Python
# dependencies are embedded, in a lightweight virtualenv; the
# interpreter, the standard library and OpenSSL come from the system.
#
# The virtualenv is created at its final path *inside the build root*
# with the target's system Python (--python). Its console script
# shebangs, which point at the build root, are rewritten to the final
# prefix; pyvenv.cfg and the python symlinks already reference the
# system interpreter, not the build root. The build therefore does
# not require root. Building inside the target distribution container
# (as the CI does) guarantees the venv matches the target's Python.
#
# Python dependencies are installed from uv.lock (uv export --locked)
# with hash verification: same supply-chain guarantees as `uv sync`.
#
# Usage:
#   packaging/stage.sh --buildroot DIR [--unitdir DIR] [--prefix DIR]
#                      [--python BIN] [--expect-version VERSION]
#                      [--nagios-plugins-dir DIR]
#
# Options:
#   --buildroot DIR       staging root (required)
#   --unitdir DIR         systemd unit directory of the target family
#                         (default /usr/lib/systemd/system; Debian uses
#                         /lib/systemd/system)
#   --prefix DIR          final install prefix (default /usr/lib/shinken)
#   --python BIN          system Python interpreter of the target to
#                         build the venv on (default: python3 from PATH;
#                         EL8/9 recipes pass /usr/bin/python3.12)
#   --expect-version V    fail if shinken/bin/__init__.py VERSION does
#                         not match V (after removing '~'); used by the
#                         package recipes to keep versions in sync
#   --nagios-plugins-dir DIR
#                         where the distro's nagios-plugins package
#                         installs its plugins, written into
#                         \$NAGIOSPLUGINSDIR$ of resource.d/paths.cfg
#                         (default /usr/lib/nagios/plugins, correct for
#                         Debian; the RPM recipe passes
#                         %{_libdir}/nagios/plugins, i.e. lib64 on
#                         64-bit EL8/9/10)
#
# Requires: uv, bash, sed, find, grep, and the target's system Python.

set -euo pipefail

BUILDROOT=""
UNITDIR="/usr/lib/systemd/system"
PREFIX="/usr/lib/shinken"
EXPECT_VERSION=""
PYTHON_BIN="python3"
NAGIOS_PLUGINS_DIR="/usr/lib/nagios/plugins"

while [ $# -gt 0 ]; do
    case "$1" in
        --buildroot)      BUILDROOT="$2"; shift 2 ;;
        --unitdir)        UNITDIR="$2"; shift 2 ;;
        --prefix)         PREFIX="$2"; shift 2 ;;
        --python)         PYTHON_BIN="$2"; shift 2 ;;
        --expect-version) EXPECT_VERSION="$2"; shift 2 ;;
        --nagios-plugins-dir) NAGIOS_PLUGINS_DIR="$2"; shift 2 ;;
        *) echo "Unknown option: $1" >&2; exit 2 ;;
    esac
done

if [ -z "$BUILDROOT" ]; then
    echo "--buildroot is required" >&2
    exit 2
fi

SRC=$(cd "$(dirname "$0")/.." && pwd)
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

fail() {
    echo "stage.sh: ERROR: $*" >&2
    exit 1
}

# --- 0. version sanity check ------------------------------------------------

VERSION=$(sed -n 's/^VERSION = "\(.*\)"/\1/p' "$SRC/shinken/bin/__init__.py")
[ -n "$VERSION" ] || fail "could not read VERSION from shinken/bin/__init__.py"

if [ -n "$EXPECT_VERSION" ]; then
    # package versions may write rc as '~rc' (3.0.0~rc1); normalize
    norm() { tr -d '~' <<< "$1"; }
    if [ "$(norm "$VERSION")" != "$(norm "$EXPECT_VERSION")" ]; then
        fail "version mismatch: shinken/bin/__init__.py has $VERSION but the package recipe expects $EXPECT_VERSION (bump both on release)"
    fi
fi

# --- 1. build the wheel ------------------------------------------------------

# Remove residual build/ and dist/ trees from the source directory
# BEFORE building: setuptools reuses a stale build/lib tree, so files
# from a previous build (e.g. the removed shinken/webui dead code,
# audit finding C-2) would silently end up in the wheel even though
# they are no longer part of the package discovery.
rm -rf "$SRC/build" "$SRC/dist"

echo "stage.sh: building wheel"
(cd "$SRC" && uv build --wheel --out-dir "$WORK/dist" >/dev/null)

# --- 2. export locked dependencies (with hashes) ----------------------------

echo "stage.sh: exporting locked dependencies"
(cd "$SRC" && uv export --locked --no-dev --no-emit-project -o "$WORK/requirements.txt" >/dev/null)

# --- 3. create the virtualenv on the target's system Python ------------------

VENV="$BUILDROOT$PREFIX/venv"
PY_VERSION=$("$PYTHON_BIN" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')
case "$PY_VERSION" in
    3.12|3.13|3.14) ;;
    *) fail "system Python $PYTHON_BIN is $PY_VERSION; Shinken requires Python >= 3.12" ;;
esac

echo "stage.sh: creating venv on system Python $PYTHON_BIN ($PY_VERSION)"
mkdir -p "$BUILDROOT$PREFIX"
uv venv --python "$PYTHON_BIN" "$VENV" >/dev/null

STAGED_PY="$VENV/bin/python"
[ -x "$STAGED_PY" ] || fail "staged python not executable: $STAGED_PY"

# The activate* scripts are useless for systemd daemons and hardcode
# the build root path: drop them from the packaged venv.
rm -f "$VENV"/bin/activate* "$VENV"/bin/deactivate.bat "$VENV"/bin/pydoc.bat

# --- 4. install locked deps + the shinken wheel into the venv -----------------

echo "stage.sh: installing locked dependencies (hash-verified)"
uv pip sync --python "$STAGED_PY" "$WORK/requirements.txt" >/dev/null
echo "stage.sh: installing shinken $VERSION"
uv pip install --python "$STAGED_PY" --no-deps "$WORK"/dist/*.whl >/dev/null

find "$VENV" -type d -name '__pycache__' -exec rm -rf {} + 2>/dev/null || true

# --- 5. rewrite absolute references from buildroot to final prefix ----------

# Every console script in venv/bin carries an absolute shebang
# pointing at the build root python: the shinken entry points AND the
# dependency scripts (cheroot, ...). rpm's check-buildroot aborts the
# build when a buildroot path remains in the installed files, so
# rewrite them all. Only text files are touched; the python symlinks
# already point at the system interpreter.
for script in "$VENV/bin"/*; do
    [ -f "$script" ] || continue
    if [ "$(head -c 2 "$script")" = '#!' ]; then
        sed -i "1s|^#!$BUILDROOT$PREFIX|#!$PREFIX|" "$script"
    fi
done
# No build root path may remain in any installed text file:
# check-buildroot scans the whole build root, not just bin/.
# -I skips binary files.
LEFTOVERS=$(grep -rlI "$BUILDROOT" "$BUILDROOT" 2>/dev/null || true)
if [ -n "$LEFTOVERS" ]; then
    fail "build root path left in staged files: $(echo "$LEFTOVERS" | head -5)"
fi

# --- 6. /usr/bin symlinks ----------------------------------------------------

# Relative symlinks: they keep working whatever the final prefix is and
# avoid the rpm "absolute symlink" check-files warning.
mkdir -p "$BUILDROOT/usr/bin"
for name in shinken shinken-arbiter shinken-broker \
            shinken-poller shinken-reactionner shinken-receiver shinken-scheduler; do
    target=$(realpath -m --relative-to="$BUILDROOT/usr/bin" "$VENV/bin/$name")
    ln -sf "$target" "$BUILDROOT/usr/bin/$name"
done

# --- 7. modules and plugins --------------------------------------------------

# The daemons refuse to start if modules_dir does not exist
# (daemon.find_modules_path raises RuntimeError), so the directory must
# ship even when empty. The dummy_* modules are test/development
# fixtures: they stay in the source repository (used by the test suite)
# but are intentionally NOT shipped in the packages. Only a README is
# installed to tell admins where to drop their own modules.
mkdir -p "$BUILDROOT/var/lib/shinken/modules" "$BUILDROOT$PREFIX/libexec"
cat > "$BUILDROOT/var/lib/shinken/modules/README" <<'README_EOF'
This directory holds the Shinken modules loaded by the daemons
(modules_dir in /etc/shinken/shinken.cfg and /etc/shinken/daemons/*.ini).

Drop your own modules here, one subdirectory per module, and declare
them in /etc/shinken/modules/*.cfg.

The dummy_* modules used by the test suite are intentionally NOT
shipped in the packages; they live in the source repository's
modules/ directory.
README_EOF
cp -a "$SRC/libexec/." "$BUILDROOT$PREFIX/libexec/"

# --- 8. configuration --------------------------------------------------------

echo "stage.sh: staging configuration into $BUILDROOT/etc/shinken"
mkdir -p "$BUILDROOT/etc/shinken"
cp -a "$SRC/etc/." "$BUILDROOT/etc/shinken/"

# Certificates and private keys must NOT ship in the package: everyone
# would share the same keys. They are generated at install time by
# gen-certs.sh, only when missing. Keep just a README in certs/.
rm -rf "$BUILDROOT/etc/shinken/certs"
mkdir -p "$BUILDROOT/etc/shinken/certs"
cat > "$BUILDROOT/etc/shinken/certs/README" <<'README_EOF'
SSL certificates for the Shinken daemons live here
(ca_cert/server_cert/server_key in shinken.cfg and daemons/*.ini).

No certificate or private key is shipped in the package. On installation,
/usr/lib/shinken/gen-certs.sh generates a self-signed local CA and a
server certificate here, only if they are missing (existing files are
never overwritten). SSL is disabled by default (use_ssl=0); set
use_ssl=1 to enable it once certificates exist.

To use your own CA instead, replace ca.pem, server.cert and server.key
before enabling SSL.
README_EOF

# Certificate generation helper, called by the package post-install
# scriptlet (debian/postinst and rpm %post).
install -m 0755 "$SRC/packaging/gen-certs.sh" "$BUILDROOT$PREFIX/gen-certs.sh"

# Inter-daemon shared secret generation helper, called by the package
# post-install scriptlet. Generates /etc/shinken/shared_secret (0640
# root:nagios) only when missing; never shipped in the package.
install -m 0755 "$SRC/packaging/gen-shared-secret.sh" "$BUILDROOT$PREFIX/gen-shared-secret.sh"

# Main configuration: persistent work dir, pid in /run, logs in /var/log,
# modules in /var/lib/shinken/modules (same convention as the source
# etc/shinken.cfg.in and etc/daemons/*.ini.in).
sed -e 's|^workdir=.*|workdir=/var/lib/shinken|' \
    -e 's|^lock_file=.*|lock_file=/run/shinken/arbiterd.pid|' \
    -e 's|^local_log=.*|local_log=/var/log/shinken/arbiterd.log|' \
    -e "s|^modules_dir=.*|modules_dir=/var/lib/shinken/modules|" \
    "$BUILDROOT/etc/shinken/shinken.cfg.in" > "$BUILDROOT/etc/shinken/shinken.cfg"
rm "$BUILDROOT/etc/shinken/shinken.cfg.in"

# Satellite daemon configurations.
for ini in "$BUILDROOT/etc/shinken/daemons/"*.ini.in; do
    name=$(basename "$ini" .ini.in)
    sed -e 's|^workdir = .*|workdir = /var/lib/shinken|' \
        -e "s|^pidfile=.*|pidfile=/run/shinken/$name.pid|" \
        -e "s|^modules_dir=.*|modules_dir=/var/lib/shinken/modules|" \
        "$ini" > "$BUILDROOT/etc/shinken/daemons/$name.ini"
    rm "$ini"
done

# Plugin directory macro must point at the packaged plugins.
sed -i "s|^\\\$PLUGINSDIR\\\$=.*|\$PLUGINSDIR$=$PREFIX/libexec|" \
    "$BUILDROOT/etc/shinken/resource.d/paths.cfg"

# Nagios plugins macro must point at the distro's nagios-plugins
# directory (lib64 on 64-bit EL, lib on Debian-like distros).
sed -i "s|^\\\$NAGIOSPLUGINSDIR\\\$=.*|\$NAGIOSPLUGINSDIR$=$NAGIOS_PLUGINS_DIR|" \
    "$BUILDROOT/etc/shinken/resource.d/paths.cfg"

# --- 9. systemd units, tmpfiles, logrotate ----------------------------------

mkdir -p "$BUILDROOT$UNITDIR" "$BUILDROOT/usr/lib/tmpfiles.d" "$BUILDROOT/etc/logrotate.d"
cp "$SRC/packaging/systemd/"*.service "$BUILDROOT$UNITDIR/"
cp "$SRC/packaging/tmpfiles.d/shinken.conf" "$BUILDROOT/usr/lib/tmpfiles.d/"
cp "$SRC/packaging/logrotate.d/shinken" "$BUILDROOT/etc/logrotate.d/"

# --- 9b. man pages -----------------------------------------------------------

# Gzipped here so deb and rpm contents stay identical: dh_compress skips
# already-compressed files, and the rpm spec disables __os_install_post
# (so no brp-compress on the rpm side).
mkdir -p "$BUILDROOT/usr/share/man/man8"
for page in "$SRC/packaging/man/"*.8; do
    gzip -9 -c "$page" > "$BUILDROOT/usr/share/man/man8/$(basename "$page").gz"
done

# --- 10. runtime directories -------------------------------------------------

mkdir -p "$BUILDROOT/var/lib/shinken" "$BUILDROOT/var/log/shinken"

echo "stage.sh: staged shinken $VERSION into $BUILDROOT"
