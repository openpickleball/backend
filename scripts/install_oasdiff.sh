#!/bin/sh
# Installs oasdiff, pinned to one version and checked against its sha256,
# into the directory given as the first argument (ADR 0121, #521). The
# partner contract check (.github/workflows/api-contract.yml) and the
# release workflow's changelog (.github/workflows/release.yml) run it.
#
# Dependabot cannot update a downloaded binary. To upgrade, change
# OASDIFF_VERSION and OASDIFF_SHA256 together, taking the sha256 of
# oasdiff_<version>_linux_amd64.tar.gz from the release's checksums.txt.
set -eu

OASDIFF_VERSION=1.42.0
OASDIFF_SHA256=38e86350eac8a1cb6e0dfe2e87b0fee04ebb44f552e2db693ce7284cbaed9462

target=${1:?usage: install_oasdiff.sh DIRECTORY}
tarball="oasdiff_${OASDIFF_VERSION}_linux_amd64.tar.gz"
cd "$target"
curl --fail --silent --show-error --location --proto '=https' --tlsv1.2 \
  --output "$tarball" \
  "https://github.com/oasdiff/oasdiff/releases/download/v${OASDIFF_VERSION}/${tarball}"
echo "${OASDIFF_SHA256}  ${tarball}" | sha256sum -c -
tar -xzf "$tarball" oasdiff
rm "$tarball"
./oasdiff --version
