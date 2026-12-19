#!/usr/bin/env bash
# Shinken package staging.
#
# Stages a complete, self-contained Shinken installation into a build
# root. Used by both the RPM spec (packaging/rpm/shinken.spec) and the
# Debian rules (packaging/debian/rules) so both package families share
# exactly the same content:
#
#   <buildroot>/usr/lib/shinken/python/   bundled CPython 3.12 runtime
#                                        (python-build-standalone, via uv)
#                                        with shinken and its locked
#                                        dependencies installed into it
#   <buildroot>/usr/lib/shinken/modules/  modules shipped with shinken
#   <buildroot>/usr/lib/shinken/libexec/  plugins shipped with shinken
#   <buildroot>/usr/bin/shinken-*         symlinks into the runtime
#   <buildroot>/etc/shinken/              configuration (templates rendered)
#   <buildroot><unitdir>/shinken-*.service systemd units
#   <buildroot>/usr/lib/tmpfiles.d/       /run/shinken creation
#   <buildroot>/etc/logrotate.d/shinken   log rotation
#   <buildroot>/usr/share/man/man8/       daemon man pages (gzipped)
#   <buildroot>/var/lib/shinken/          work directory
#   <buildroot>/var/log/shinken/          log directory
#
# Rationale for bundling a Python runtime: the project requires
# Python >= 3.12, which no supported target ships in its repositories
# as a single common version (AlmaLinux has 3.12 in AppStream on
# 8.10/9 and as platform Python on 10, but Debian 12 ships 3.11),
# so depending on a system Python would make the packages uninstallable
# on most targets or require per-target variants. The bundled runtime
# is the uv-managed python-build-standalone CPython, which is
# relocatable.
#
# The runtime is installed at its final path *inside the build root*
# and the absolute references it contains (script shebangs) are
# rewritten from the build root prefix to the final prefix. The build
# therefore does not require root and produces the same result on any
# machine.
#
# Python dependencies are installed from uv.lock (uv export --locked)
# with hash verification: same supply-chain guarantees as `uv sync`.
#
# Usage:
#   packaging/stage.sh --buildroot DIR [--unitdir DIR] [--prefix DIR]
#                      [--expect-version VERSION]
#
# Options:
#   --buildroot DIR       staging root (required)
#   --unitdir DIR         systemd unit directory of the target family
#                         (default /usr/lib/systemd/system; Debian uses
#                         /lib/systemd/system)
#   --prefix DIR          final install prefix of the runtime
#                         (default /usr/lib/shinken)
#   --expect-version V    fail if shinken/bin/__init__.py VERSION does
#                         not match V (after removing '~'); used by the
#                         package recipes to keep versions in sync
#
# Requires: uv, bash, sed, find, grep.

set -euo pipefail

BUILDROOT=""
UNITDIR="/usr/lib/systemd/system"
PREFIX="/usr/lib/shinken"
EXPECT_VERSION=""
PYTHON_VERSION="3.12"

while [ $# -gt 0 ]; do
    case "$1" in
        --buildroot)      BUILDROOT="$2"; shift 2 ;;
        --unitdir)        UNITDIR="$2"; shift 2 ;;
        --prefix)         PREFIX="$2"; shift 2 ;;
        --expect-version) EXPECT_VERSION="$2"; shift 2 ;;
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

echo "stage.sh: building wheel"
(cd "$SRC" && uv build --wheel --out-dir "$WORK/dist" >/dev/null)

# --- 2. export locked dependencies (with hashes) ----------------------------

echo "stage.sh: exporting locked dependencies"
(cd "$SRC" && uv export --locked --no-dev --no-emit-project -o "$WORK/requirements.txt" >/dev/null)

# --- 3. fetch the managed CPython runtime -----------------------------------

echo "stage.sh: fetching CPython $PYTHON_VERSION (python-build-standalone)"
uv python install "$PYTHON_VERSION" >/dev/null
PYBIN=$(uv python find --managed-python "$PYTHON_VERSION")
PYROOT=$(dirname "$(dirname "$(readlink -f "$PYBIN")")")

# --- 4. stage the runtime at its final path inside the build root -----------

echo "stage.sh: staging runtime into $BUILDROOT$PREFIX/python"
mkdir -p "$BUILDROOT$PREFIX"
cp -a "$PYROOT" "$BUILDROOT$PREFIX/python"

# Trim what a monitoring daemon never needs: the stdlib test suite,
# idle, ensurepip, tkinter/tcl/tk (no GUI in the daemons), pip (the
# runtime is EXTERNALLY-MANAGED, packages come from the package
# manager) and bytecode caches (regenerated at runtime).
PYLIB="$BUILDROOT$PREFIX/python/lib/python$PYTHON_VERSION"
rm -rf "$PYLIB/test" "$PYLIB/idlelib" "$PYLIB/ensurepip" "$PYLIB/tkinter"
rm -f "$PYLIB/lib-dynload/_tkinter"*.so
rm -rf "$BUILDROOT$PREFIX/python/lib/tcl9" "$BUILDROOT$PREFIX/python/lib/tcl9.0" \
       "$BUILDROOT$PREFIX/python/lib/tk9.0" "$BUILDROOT$PREFIX/python/lib/thread"* \
       "$BUILDROOT$PREFIX/python/lib/itcl"*
rm -f "$BUILDROOT$PREFIX/python/lib/libtcl"*.so* "$BUILDROOT$PREFIX/python/lib/libtk"*.so*
rm -rf "$PYLIB/site-packages/pip" "$PYLIB/site-packages/pip-"*.dist-info
rm -f "$BUILDROOT$PREFIX/python/bin/idle"* "$BUILDROOT$PREFIX/python/bin/pydoc"* \
      "$BUILDROOT$PREFIX/python/bin/pip"*
find "$BUILDROOT$PREFIX/python" -type d -name '__pycache__' -exec rm -rf {} + 2>/dev/null || true

STAGED_PY="$BUILDROOT$PREFIX/python/bin/python$PYTHON_VERSION"
[ -x "$STAGED_PY" ] || fail "staged python not executable: $STAGED_PY"

# The copied runtime carries uv's EXTERNALLY-MANAGED marker, which makes
# uv/pip refuse to install into it. This copy is ours to populate:
# remove the marker for the install, then put it back so the shipped
# runtime stays protected against accidental pip installs (it is
# managed by the package manager).
MARKER="$PYLIB/EXTERNALLY-MANAGED"
rm -f "$MARKER"

# --- 5. install locked deps + the shinken wheel into the runtime ------------

echo "stage.sh: installing locked dependencies (hash-verified)"
uv pip sync --python "$STAGED_PY" "$WORK/requirements.txt" >/dev/null
echo "stage.sh: installing shinken $VERSION"
uv pip install --python "$STAGED_PY" --no-deps "$WORK"/dist/*.whl >/dev/null

cat > "$MARKER" <<'EOF'
[externally-managed]
Error=This Python runtime is bundled with the shinken package and is
managed by the package manager (rpm/dpkg). Do not install packages into
it directly; they would be lost on the next package upgrade.
EOF

# --- 6. rewrite absolute references from buildroot to final prefix ----------

# Every console script in python/bin carries an absolute shebang
# pointing at the buildroot python: the shinken entry points AND the
# dependency scripts (pygmentize, typer, cheroot, ...). rpm's
# check-buildroot aborts the build when a buildroot path remains in
# the installed files, so rewrite them all. Only text files are
# touched: the python binary itself is ELF and stays byte-identical.
for script in "$BUILDROOT$PREFIX/python/bin"/*; do
    [ -f "$script" ] || continue
    if [ "$(head -c 2 "$script")" = '#!' ]; then
        sed -i "1s|^#!$BUILDROOT$PREFIX|#!$PREFIX|" "$script"
    fi
done
# No build root path may remain in any installed text file:
# check-buildroot scans the whole build root, not just bin/.
# -I skips binary files (the relocatable runtime must stay untouched).
LEFTOVERS=$(grep -rlI "$BUILDROOT" "$BUILDROOT" 2>/dev/null || true)
if [ -n "$LEFTOVERS" ]; then
    fail "build root path left in staged files: $(echo "$LEFTOVERS" | head -5)"
fi

# --- 7. /usr/bin symlinks ----------------------------------------------------

# Relative symlinks: they keep working whatever the final prefix is and
# avoid the rpm "absolute symlink" check-files warning.
mkdir -p "$BUILDROOT/usr/bin"
for name in shinken shinken-arbiter shinken-broker shinken-discovery \
            shinken-poller shinken-reactionner shinken-receiver shinken-scheduler; do
    target=$(realpath -m --relative-to="$BUILDROOT/usr/bin" "$BUILDROOT$PREFIX/python/bin/$name")
    ln -sf "$target" "$BUILDROOT/usr/bin/$name"
done

# --- 8. modules and plugins --------------------------------------------------

mkdir -p "$BUILDROOT$PREFIX/modules" "$BUILDROOT$PREFIX/libexec"
cp -a "$SRC/modules/." "$BUILDROOT$PREFIX/modules/"
cp -a "$SRC/libexec/." "$BUILDROOT$PREFIX/libexec/"

# --- 9. configuration --------------------------------------------------------

echo "stage.sh: staging configuration into $BUILDROOT/etc/shinken"
mkdir -p "$BUILDROOT/etc/shinken"
cp -a "$SRC/etc/." "$BUILDROOT/etc/shinken/"

# Main configuration: persistent work dir, pid in /run, logs in /var/log,
# modules in the package prefix.
sed -e 's|^workdir=.*|workdir=/var/lib/shinken|' \
    -e 's|^lock_file=.*|lock_file=/run/shinken/arbiterd.pid|' \
    -e 's|^local_log=.*|local_log=/var/log/shinken/arbiterd.log|' \
    -e "s|^modules_dir=.*|modules_dir=$PREFIX/modules|" \
    "$BUILDROOT/etc/shinken/shinken.cfg.in" > "$BUILDROOT/etc/shinken/shinken.cfg"
rm "$BUILDROOT/etc/shinken/shinken.cfg.in"

# Satellite daemon configurations.
for ini in "$BUILDROOT/etc/shinken/daemons/"*.ini.in; do
    name=$(basename "$ini" .ini.in)
    sed -e 's|^workdir = .*|workdir = /var/lib/shinken|' \
        -e "s|^pidfile=.*|pidfile=/run/shinken/$name.pid|" \
        -e "s|^modules_dir=.*|modules_dir=$PREFIX/modules|" \
        "$ini" > "$BUILDROOT/etc/shinken/daemons/$name.ini"
    rm "$ini"
done

# Plugin directory macro must point at the packaged plugins.
sed -i "s|^\\\$PLUGINSDIR\\\$=.*|\$PLUGINSDIR$=$PREFIX/libexec|" \
    "$BUILDROOT/etc/shinken/resource.d/paths.cfg"

# --- 10. systemd units, tmpfiles, logrotate ----------------------------------

mkdir -p "$BUILDROOT$UNITDIR" "$BUILDROOT/usr/lib/tmpfiles.d" "$BUILDROOT/etc/logrotate.d"
cp "$SRC/packaging/systemd/"*.service "$BUILDROOT$UNITDIR/"
cp "$SRC/packaging/tmpfiles.d/shinken.conf" "$BUILDROOT/usr/lib/tmpfiles.d/"
cp "$SRC/packaging/logrotate.d/shinken" "$BUILDROOT/etc/logrotate.d/"

# --- 10b. man pages -----------------------------------------------------------

# Gzipped here so deb and rpm contents stay identical: dh_compress skips
# already-compressed files, and the rpm spec disables __os_install_post
# (so no brp-compress on the rpm side).
mkdir -p "$BUILDROOT/usr/share/man/man8"
for page in "$SRC/packaging/man/"*.8; do
    gzip -9 -c "$page" > "$BUILDROOT/usr/share/man/man8/$(basename "$page").gz"
done

# --- 11. runtime directories -------------------------------------------------

mkdir -p "$BUILDROOT/var/lib/shinken" "$BUILDROOT/var/log/shinken"

echo "stage.sh: staged shinken $VERSION into $BUILDROOT"
