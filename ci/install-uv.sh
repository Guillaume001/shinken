#!/usr/bin/env bash
# Install the pinned uv binary, sha256-verified.
#
# Used by the CI jobs (GitHub Actions, .github/workflows/ci.yml) so
# every job runs the exact same uv, verified against known-good hashes.
# To bump uv, change UV_VERSION below AND update the hashes (fetch the
# release tarballs from
# https://github.com/astral-sh/uv/releases and sha256sum them).
#
# Environment:
#   UV_VERSION    uv version to install (default: the pinned one below)
#   INSTALL_DIR   installation directory (default: /usr/local/bin,
#                 override for non-root use, e.g. $HOME/.local/bin)

set -euo pipefail

UV_VERSION="${UV_VERSION:-0.14.0}"
INSTALL_DIR="${INSTALL_DIR:-/usr/local/bin}"

arch=$(uname -m)
case "$arch" in
    x86_64)
        SHA256="5ef099434875a9c9178db4c6d058b829f9b0619aaf9258ee38dec848acc216b9"
        ;;
    aarch64)
        SHA256="8c02faed8eca1fba99194a9ee56c4795ff78d894bb28559cc2898257d7a88fef"
        ;;
    *)
        echo "install-uv.sh: unsupported architecture: $arch" >&2
        exit 1
        ;;
esac

url="https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/uv-${arch}-unknown-linux-gnu.tar.gz"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

echo "install-uv.sh: installing uv ${UV_VERSION} (${arch}) from ${url}"
mkdir -p "$INSTALL_DIR"
curl -fsSL -o "$tmp/uv.tar.gz" "$url"
echo "$SHA256  $tmp/uv.tar.gz" | sha256sum -c -
tar -xzf "$tmp/uv.tar.gz" -C "$tmp"
install -m 0755 "$tmp/uv-${arch}-unknown-linux-gnu/uv" "$INSTALL_DIR/uv"
install -m 0755 "$tmp/uv-${arch}-unknown-linux-gnu/uvx" "$INSTALL_DIR/uvx"
"$INSTALL_DIR/uv" --version
