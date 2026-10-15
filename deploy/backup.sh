#!/usr/bin/env bash
set -Eeuo pipefail
echo 'BLOCKED: verified PostgreSQL WAL/PITR, off-host backup and recovery are not implemented.' >&2
echo 'No backup was created. See docs/29-DOCKER-DELIVERY-AND-OPERATIONS.md.' >&2
exit 2
