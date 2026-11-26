#!/usr/bin/env bash
set -Eeuo pipefail
root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
archive_usage='Usage: deploy/restore-drill.sh archive OUTPUT.dump [IMAGE [MEDIA_DIRECTORY]]'

case "${1:-}" in
  logical)
    if [[ $# -ne 2 || -z "$2" ]]; then
      echo 'Usage: deploy/restore-drill.sh logical IMAGE' >&2
      exit 2
    fi
    exec "${PYTHON_BIN:-python3}" "$root/scripts/drill_database_restore.py" --image "$2"
    ;;
  pitr)
    if [[ $# -ne 1 ]]; then
      echo 'Usage: deploy/restore-drill.sh pitr' >&2
      exit 2
    fi
    exec "${PYTHON_BIN:-python3}" "$root/scripts/drill_pitr.py"
    ;;
  archive)
    if [[ $# -lt 2 || $# -gt 4 || -z "$2" ]]; then
      echo "$archive_usage" >&2
      exit 2
    fi
    args=(--archive "$2")
    if [[ $# -ge 3 ]]; then
      if [[ -z "$3" ]]; then echo "$archive_usage" >&2; exit 2; fi
      args+=(--image "$3")
    fi
    if [[ $# -eq 4 ]]; then
      if [[ -z "$4" ]]; then echo "$archive_usage" >&2; exit 2; fi
      args+=(--media-directory "$4")
    fi
    exec "${PYTHON_BIN:-python3}" "$root/scripts/drill_database_restore.py" "${args[@]}"
    ;;
  *)
    echo 'Usage: deploy/restore-drill.sh {logical IMAGE|pitr}' >&2
    echo "$archive_usage" >&2
    exit 2
    ;;
esac
