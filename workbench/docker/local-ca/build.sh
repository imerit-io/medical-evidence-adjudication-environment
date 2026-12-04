#!/usr/bin/env bash
# Build the office environment's image locally, as office-environment:local.
#
#   WORKBENCH_EXTRA_CA=/path/to/proxy-ca.pem bash workbench/docker/local-ca/build.sh
#
# With WORKBENCH_EXTRA_CA set, the build runs on a Debian base that trusts that
# certificate (see the Dockerfile here); without it, it's a plain build. Either
# way the office environment's Dockerfile is used as it is. Extra arguments go to
# buildx.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$here/../../.." && pwd)"
tag="${ENV_IMAGE:-office-environment:local}"

extra=()
if [[ -n "${WORKBENCH_EXTRA_CA:-}" ]]; then
  [[ -f "$WORKBENCH_EXTRA_CA" ]] || { echo "WORKBENCH_EXTRA_CA: no file $WORKBENCH_EXTRA_CA" >&2; exit 1; }
  ca_dir="$(mktemp -d)"
  trap 'rm -rf "$ca_dir"' EXIT
  cp "$WORKBENCH_EXTRA_CA" "$ca_dir/extra-ca.crt"
  docker buildx build --load --build-context ca="$ca_dir" \
    -t workbench-local-base:trixie-slim "$here"
  extra=(--build-context debian:trixie-slim=docker-image://workbench-local-base:trixie-slim)
fi

docker buildx build --load ${extra[@]+"${extra[@]}"} \
  -f "$repo/office-environment/environment/Dockerfile" -t "$tag" "$@" "$repo/office-environment"
