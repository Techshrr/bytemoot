#!/bin/sh
set -eu

wal_name="$1"
wal_path="$2"
umask 077

spool="/var/lib/bytemoot-wal-spool"
mkdir -p "${spool}/pending" "${spool}/staging" "${spool}/encrypted"

free_pct="$(df -P "$spool" | awk 'NR==2 {gsub(/%/, "", $5); print 100 - $5}')"
[ "${free_pct:-0}" -ge 10 ] || {
  echo "WAL spool disk headroom below 10%" >&2
  exit 1
}

dst="${spool}/pending/${wal_name}"
tmp="${spool}/staging/${wal_name}.$$"
if [ -f "$dst" ]; then
  cmp -s "$wal_path" "$dst" && exit 0 || exit 1
fi
cp "$wal_path" "$tmp" && mv -f "$tmp" "$dst"
