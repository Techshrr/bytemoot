# Upgrade, Backup, and Recovery Guide

Official repository: https://github.com/Techshrr/bytemoot

## Immutable GHCR Image Releases

Production and staging deployments MUST pin an immutable GHCR SHA256 digest produced by
`.github/workflows/release-image.yml` (`ghcr.io/techshrr/bytemoot@sha256:<64-hex>`).
Mutable tags (`:latest`, `:main`, `:v1.0.0`) are rejected by `deploy/install.sh`,
`deploy/upgrade.sh`, and `deploy/restore.sh`.

Authenticate each deployment host to GHCR using a scoped read-only `read:packages` token
(rotated per policy; never committed to git or stored in `.env`).

## First-Time Installation

```bash
bash scripts/preflight.sh .env
BYTEMOOT_RELEASE_READY=true bash deploy/install.sh --approved --env-file .env
```

`deploy/install.sh` refuses to run if a PostgreSQL container already exists for
`COMPOSE_PROJECT_NAME`, applies migrations, runs `python manage.py check --deploy`, verifies
local media write (when R2 is not configured), starts services, verifies `/healthz` and
`/readyz`, and reloads Nginx.

## Standard Upgrade (with Mandatory Pre-Upgrade Backup & Auto-Rollback)

```bash
BYTEMOOT_RELEASE_READY=true bash deploy/upgrade.sh \
  --approved \
  --image ghcr.io/techshrr/bytemoot@sha256:<target-digest> \
  --env-file .env \
  [--encrypt-passphrase-file /etc/bytemoot/backup-secrets/backup_passphrase]
```

What `deploy/upgrade.sh` enforces:
1. Runs `scripts/preflight.sh` and validates the target SHA256 digest and project name.
2. Creates a verified pre-upgrade backup via `deploy/backup.sh` (`pg_dump` + `pg_restore` decode + `export_media_manifest` + `SHA256SUMS`, optionally AES-256-CBC encrypted).
3. Pulls the immutable digest, atomically pins `BYTEMOOT_IMAGE` in `.env` (`0600`), and applies forward migrations (`manage.py migrate --noinput`).
4. Recreates application containers, executes `nginx -s reload` to refresh upstream DNS, and polls `/healthz` and `/readyz`.
5. **Automatic rollback**: If migrations, container recreation, or readiness probes fail, the script automatically restores the previous `BYTEMOOT_IMAGE`, recreates services, reloads Nginx, verifies `/healthz` + `/readyz`, logs `action=auto-rollback`, and exits non-zero.

## Explicit Application Rollback

```bash
BYTEMOOT_RELEASE_READY=true bash deploy/upgrade.sh \
  --approved \
  --rollback \
  --image ghcr.io/techshrr/bytemoot@sha256:<previous-digest> \
  --env-file .env
```

Rollback mode intentionally **preserves the database schema** and never runs reverse
migrations on populated data. For schema-level recovery, restore a verified backup or PITR
snapshot into a clean database using `deploy/restore.sh`.

## Encrypted Backup (BMENC1 AES-256-GCM AEAD), Off-Site Upload, and Disaster Recovery

ByteMoot encrypts backups, PITR bundles, and WAL segments with **`BMENC1` chunked streaming
AES-256-GCM (AEAD)** using `cryptography.hazmat.primitives.ciphers.aead.AESGCM` and
`PBKDF2-HMAC-SHA256` (`600,000` iterations, fresh random 16-byte salt & 12-byte base nonce,
full 128-bit GCM tags, header/chunk-index/final-flag AAD). See
[docs/31-BACKUP-AUTHENTICATED-ENCRYPTION-SPEC.md](docs/31-BACKUP-AUTHENTICATED-ENCRYPTION-SPEC.md)
for the binary specification, key custody rules, and explicit offline legacy CBC migration.

1. **Create an AEAD-authenticated encrypted backup bundle (+ media)**:
   ```bash
   bash deploy/backup.sh \
     --project bytemoot-prod \
     --output-dir /var/backups/bytemoot \
     --env-file .env \
     --include-media \
     --encrypt-passphrase-file /etc/bytemoot/backup-secrets/backup_passphrase
   ```
   Outer `.sha256` and inner `SHA256SUMS` detect transfer corruption and inventory files only;
   **cryptographic authenticity is enforced exclusively by `BMENC1` AES-256-GCM AEAD**.
   Legacy unauthenticated OpenSSL CBC (`Salted__`) archives are rejected with no automatic
   downgrade.
2. **Upload to an isolated off-site S3/R2 backup bucket**:
   ```bash
   BACKUP_S3_ACCESS_KEY_ID_FILE=/etc/bytemoot/backup-secrets/access_key_id \
   BACKUP_S3_SECRET_ACCESS_KEY_FILE=/etc/bytemoot/backup-secrets/secret_access_key \
   python3 deploy/offsite-backup.py upload \
     --endpoint-url https://<account>.r2.cloudflarestorage.com \
     --bucket bytemoot-backups \
     --key prod/<bundle>.tar.gz.enc \
     --file /var/backups/bytemoot/<bundle>.tar.gz.enc
   ```
   (`deploy/offsite-backup.py` verifies `BMENC1` magic before upload and refuses legacy CBC.)
3. **Download, authenticate, and restore onto a clean recovery host**:
   - Download via `deploy/offsite-backup.py download` (verifies transport SHA-256 and `BMENC1` header).
   - Restore via `deploy/restore.sh` (authenticates the entire AEAD stream + metadata identity/age
     BEFORE `safe-extract` anti-traversal/no-symlink extraction, and refuses populated databases):
   ```bash
   BYTEMOOT_RELEASE_READY=true bash deploy/restore.sh \
     --approved \
     --confirm-empty-db \
     --backup /tmp/restore/<bundle>.tar.gz.enc \
     --decrypt-passphrase-file /etc/bytemoot/backup-secrets/backup_passphrase \
     --expect-source-project bytemoot-prod \
     --max-backup-age-hours 24 \
     --env-file /opt/bytemoot/.env
   ```
4. **Authenticated PITR & WAL archiving**:
   - Per-segment WAL AEAD archive + off-site persistence: `deploy/wal-archive.sh archive` / `restore`.
   - PITR basebackup + WAL AEAD bundle: `deploy/pitr-backup.sh package` / `extract`.

## Historical Notes (M1 -> M2a Development)

Preserving existing volumes and secrets during early M1/M2 development required running
`bash scripts/init-local-secrets.sh` to generate missing `redis_password`,
`invitation_code_key`, and `invitation_email_key` files before running `migrate --noinput`.
Reversing `accounts.0001_initial` deletes user data and is permitted only in disposable test
databases.
