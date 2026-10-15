#!/usr/bin/env bash
set -Eeuo pipefail
cd "$(dirname "$0")/.."
[[ "${1:-}" == '--approved' ]] || { echo 'REFUSED: owner approval required.' >&2; exit 2; }
[[ "${BYTEMOOT_RELEASE_READY:-}" == 'true' ]] || { echo 'REFUSED: readiness gate closed.' >&2; exit 2; }
bash scripts/preflight.sh
echo 'BLOCKED: tested database backup, restore, migration and image rollback are not implemented yet.' >&2
exit 2
