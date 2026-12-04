#!/usr/bin/env bash
# Build workbench-env:local on top of the office environment's image, with the
# review app (workbench/assessment) installed.
#
#   first, office-environment:local: docker build -f environment/Dockerfile in
#   office-environment/ (the VM), or workbench/docker/local-ca/build.sh behind a TLS proxy
#   bash workbench/docker/env/build.sh        # then this; prints the image id
#
# ENV_IMAGE names the base (default office-environment:local), WB_IMAGE
# the result (default workbench-env:local). The manifest pins the result by its
# id: environment_image: workbench-env@sha256:<id>.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
base="${ENV_IMAGE:-office-environment:local}"
tag="${WB_IMAGE:-workbench-env:local}"

docker image inspect "$base" > /dev/null 2>&1 \
  || { echo "no $base: build it from office-environment/environment/Dockerfile (or docker/local-ca/build.sh behind a TLS proxy)" >&2; exit 1; }
# The review app's sources, and the taxonomy package it serves (R11-4), come in as build contexts (its .dockerignore
# leaves out the venv and caches); the main context stays this folder.
docker buildx build --load --build-arg BASE="$base" \
  --build-context assessment="$here/../../assessment" \
  --build-context taxonomy="$here/../../taxonomy" -t "$tag" "$here"
docker image inspect --format '{{.Id}}' "$tag"
