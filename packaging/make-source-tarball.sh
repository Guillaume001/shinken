#!/usr/bin/env bash
# Create the RPM source tarball from the working tree.
#
# rpmbuild expects Source0 to be a tarball named <name>-<version>.tar.gz
# with a top-level directory <name>-<version>/. This script builds it
# from the current working tree WITHOUT requiring git (CI container
# images may not have git available at checkout time, and actions/
# checkout falls back to a tarball without .git).
#
# The version is read from packaging/rpm/shinken.spec so the tarball
# always matches the spec's Name-Version (stage.sh additionally fails
# the build if the spec version and shinken/bin/__init__.py disagree).
#
# Usage:
#   packaging/make-source-tarball.sh OUTPUT_DIR
#
# Result: OUTPUT_DIR/shinken-<version>.tar.gz

set -euo pipefail

SRC=$(cd "$(dirname "$0")/.." && pwd)
OUT=${1:?"usage: make-source-tarball.sh OUTPUT_DIR"}

VERSION=$(grep '^Version:' "$SRC/packaging/rpm/shinken.spec" | awk '{print $2}')
[ -n "$VERSION" ] || { echo "make-source-tarball.sh: no Version: in the spec" >&2; exit 1; }
NAME="shinken-$VERSION"

mkdir -p "$OUT"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/$NAME"

# Copy the working tree, excluding VCS data and build artifacts.
# GNU tar exclude patterns match anywhere in the member name.
tar -C "$SRC" \
    --exclude='.git' \
    --exclude='.venv*' \
    --exclude='__pycache__' \
    --exclude='*.pyc' \
    --exclude='*.log' \
    --exclude='*.pid' \
    --exclude='*.egg-info' \
    --exclude='./build' \
    --exclude='./dist' \
    --exclude='./debian/shinken' \
    --exclude='./debian/.debhelper' \
    --exclude='./debian/debhelper-build-stamp' \
    --exclude='./debian/files' \
    --exclude='./debian/*.substvars' \
    --exclude='./debian/*.debhelper' \
    -cf - . | tar -C "$TMP/$NAME" -xf -

tar -C "$TMP" -czf "$OUT/$NAME.tar.gz" "$NAME"
echo "make-source-tarball.sh: created $OUT/$NAME.tar.gz"
