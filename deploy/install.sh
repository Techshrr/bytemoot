#!/usr/bin/env bash
set -Eeuo pipefail
cd "$(dirname "$0")/.."
if [[ "${1:-}" != '--approved' ]]; then
  echo 'REFUSED: owner approval required (--approved) and BYTEMOOT_RELEASE_READY=true. Nothing changed.' >&2; exit 2
fi
[[ "${BYTEMOOT_RELEASE_READY:-}" == 'true' ]] || { echo 'REFUSED: release readiness gate closed.' >&2; exit 2; }
bash scripts/preflight.sh
IMAGE=$(sed -nE 's/^BYTEMOOT_IMAGE=(.*)$/\1/p' .env | tail -1)
[[ "$IMAGE" =~ ^ghcr\.io/.+@sha256:[0-9a-f]{64}$ ]] || { echo 'REFUSED: use a verified immutable GHCR digest.' >&2; exit 2; }
[[ "$(sed -nE 's/^COMPOSE_PROJECT_NAME=(.*)$/\1/p' .env | tail -1)" == 'bytemoot-prod' ]] || { echo 'REFUSED: expected production project name.' >&2; exit 2; }
echo 'Preflight only: true production installation is blocked until database, backup, image and migration release gates pass.'
echo 'NO containers were started. Refer to docs/29-DOCKER-DELIVERY-AND-OPERATIONS.md.'
