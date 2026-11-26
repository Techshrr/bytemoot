#!/usr/bin/env bash
set -Eeuo pipefail
if [[ $# -ne 3 || "$1" != --staging || ! "$2" =~ ^bytemoot-(staging|drill)(-[a-z0-9]+)*$ ]]; then
  echo 'BLOCKED: use deploy/backup.sh --staging bytemoot-staging OUTPUT.dump.' >&2
  exit 2
fi
project="$2"
output="$3"
umask 077
mapfile -t containers < <(
  docker ps --quiet --filter "label=com.docker.compose.project=$project" \
    --filter 'label=com.docker.compose.service=postgres'
)
if [[ ${#containers[@]} -ne 1 ]]; then
  echo 'Expected exactly one running PostgreSQL container for the staging project.' >&2
  exit 2
fi
temp="$(mktemp -- "${output}.partial.XXXXXXXX")"
trap 'rm -f -- "$temp"' EXIT
docker exec --user postgres "${containers[0]}" sh -ec '
  exec pg_dump --username "$POSTGRES_USER" --format custom --dbname "$POSTGRES_DB"
' > "$temp"
# Decode table data as well as the archive header before publishing the backup.
docker exec --interactive "${containers[0]}" pg_restore --exit-on-error --file=/dev/null < "$temp"
ln -T -- "$temp" "$output"
printf 'Created staging backup %s\n' "$output"
