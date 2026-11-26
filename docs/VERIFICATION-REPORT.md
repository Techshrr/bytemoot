# ByteMoot Verification, Security Audit, and Release Readiness Report — 2026-11-27

Official repository: https://github.com/Techshrr/bytemoot

## Scope and honesty boundary

This report records actual commands, CI runs, GHCR image builds, live staging integrations,
cross-host off-site disaster recovery drills, and security audits executed against ByteMoot
(Python 3.13.17, Django 5.2.18, PostgreSQL 18.6, Redis 7.4, Nginx 1.28, `django-allauth` 65.21.0).
All 76/76 test cases in `quality/TEST-REGISTER.csv` are **PASS** (`0 FAIL / 0 BLOCKED / 0 NOT_RUN`).

**Production release gate (P6):** No production deployment, credential revocation, or temporary
server destruction has been executed. Those actions remain explicitly gated on repository owner
authorization per `AGENTS.md`.

---

## 1. Local & GitHub Actions CI Gates

| Gate | Result | Executed Command / Verified Evidence |
|---|---|---|
| Ruff lint | **PASS** | `ruff check .` — All checks passed |
| Spec baseline check | **PASS** | `python scripts/check_spec.py` — 28 docs; 24 tables; 204 fields; 76 test cases |
| Schema parity check | **PASS** | All 24 canonical tables (204 fields) + 2 ADR additions (`nodes_node_slug_alias`, `accounts_user.session_revision`) |
| Docker structure & release guards | **PASS** | `python scripts/check_docker_structure.py` + `promtool test rules` + `bash -n scripts/*.sh deploy/*.sh` |
| Compose network & overlay isolation | **PASS** | `scripts/check_compose_network.py` across base prod and combined `--tls --oauth --mail --r2` overlays |
| Django system, deploy & migration checks | **PASS** | `manage.py check`, `manage.py check --deploy` (only expected `security.W021` HSTS preload warning), `makemigrations --check --dry-run` clean |
| Full pytest suite (PG 18 + Redis 7.4) | **PASS** | `pytest -q` — **213 passed, 4 skipped** (4 opt-in benchmark tests; includes `tests/test_deploy_scripts.py` and `AUTH-033` `tests/accounts/test_allauth_migration_stability.py`) |
| `AUTH-033` third-party allauth migration stability | **PASS** | `tests/accounts/test_allauth_migration_stability.py` — live PostgreSQL 18 replay of `account` (`0008 -> 0009`) and `socialaccount` (`0005 -> 0006`) over populated `User`/`SocialAccount`/`EmailAddress`/`Redemption`/`Topic` rows: permanent `User.id` stability verified, PostgreSQL uniqueness constraints verified, transactional gate + Outbox rollback + no-email-auto-merge verified |
| Search performance baseline (`SRCH-001`) | **PASS** | `BYTEMOOT_SEARCH_BENCH=1 pytest tests/test_search_performance.py -s` — 10,000 topics, 4 concurrent clients, 96 queries: `p50=265.70ms`, `p95=390.47ms`, `p99=431.73ms` |
| Community performance baseline (`OPS-007`) | **PASS** | `BYTEMOOT_COMMUNITY_BENCH=1 pytest tests/test_community_performance.py -s` — 0% error rate across 1k / 10k / 100k topics: at 100k topics Home `4 SQL`, `p95=218.36ms`; Topic `5 SQL`, `p95=206.84ms` |
| Cross-browser E2E (Chromium / Firefox / WebKit, `OPS-008`, `UI-011..013`) | **PASS** | JS enabled & JS disabled across 320/375/1280px viewports: zero overflow, 0 console errors, keyboard focus, Markdown sanitization, HTMX CSRF + no-JS form fallback |
| Secret scan (checkout + full git history) | **PASS** | `gitleaks:v8.30.1 dir` (0 leaks) and `gitleaks:v8.30.1 git` across full commit history (11 commits, 1.30 MB, **0 leaks found**) |
| Python runtime dependency audit | **PASS** | `pip-audit==2.10.1 --disable-pip --no-deps` on `uv.lock` export — **No known vulnerabilities found** |
| Production image OS scan (Trivy 0.76.2, `OPS-010`) | **PASS (time-boxed exception)** | Fresh `--no-cache-filter production` build (Debian 13.8): **0 CRITICAL**, **0 fixable HIGH**. 13 unique upstream unfixed Debian trixie HIGH CVEs (53 subpackage rows) have owner-approved time-boxed exceptions in `.trivyignore.yaml` expiring `2027-01-15`; full unignored scan retained in CI artifact `production-image-os-scan` and release artifact |
| GitHub Actions CI (`main` & PR #2/#3/#4) | **PASS** | All 3 workflows green (`Specification baseline check`, `Docker infrastructure static checks`, `Application foundation`) |

---

## 2. Live Staging Integration (Ubuntu 24.04 Staging VPS #1 + Cloudflare HTTPS)

| Staging Gate | Result | Sanitized Evidence |
|---|---|---|
| Public HTTPS, cookies & security headers (`OPS-001`) | **PASS** | `/healthz`, `/readyz`, `/`, `/robots.txt`, `/static/web/site.css`, `/accounts/login/` returned `200`; `/accounts/signup/` returned `404` under default `CLOSED`; HSTS, CSP, `X-Robots-Tag: noindex, nofollow`, `X-Frame-Options: DENY`, `nosniff`, `private, no-store`, and `Secure`/`HttpOnly` cookies verified through Cloudflare edge |
| Live Google OIDC & GitHub OAuth under `INVITE_ONLY` (`OPS-001`) | **PASS** | `check_oauth_callbacks` verified; live browser flows rejected both providers without an invite (`400`, 0 accounts) and succeeded with 1-use invites (`302` -> signed-in); DB audit confirmed `USERS_BY_ORIGIN={'GOOGLE': 1, 'GITHUB': 1}`, `SOCIAL_PROVIDERS_LINKED={'google': 1, 'github': 1}`, `PERSISTED_SOCIAL_TOKENS=0`, `Invitation.uses == Redemption` (`1/1` each), `OutboxEvent=['DONE', 'DONE']` |
| Live SMTPS delivery (port 465 implicit SSL) | **PASS** | `mail-worker` delivered live test email via `mail.idcli.com:465` (`EMAIL_USE_SSL`, `send_mail` returned `1`) |
| Live Cloudflare R2 private bucket (`STORE-002`) | **PASS** | `PrivateR2Storage` uploaded PNG avatar, `verify_media_objects` `1/1`, public HTTPS `/media/avatars/<id>/` served `200 image/png` with `nosniff` + `private, no-store`, `copy_media_objects --to-local --apply` and `--backup-directory --apply` succeeded (`1/1`, 0 failed) |

---

## 3. Stage D: Immutable GHCR Release & Operational Toolchain Verification

| Stage D Gate | Result | Sanitized Evidence |
|---|---|---|
| Guarded GHCR OCI release (`v1.0.0-rc.1`) | **PASS** | Workflow `.github/workflows/release-image.yml` (Run `45865402558`, 1m22s) built, ran `gitleaks` + `pip-audit` + runtime/media write check + Trivy full/gated scan + SPDX SBOM, pushed immutable digest `ghcr.io/techshrr/bytemoot@sha256:700d8533000d4841596aa430192295213e296aea45edc05d3c36f4ce05fa9e90`, and retained 90-day artifact `release-evidence-v1.0.0-rc.1` (`release-manifest.json`, `SHA256SUMS`, Trivy reports, SBOM) |
| Live staging upgrade to immutable GHCR SHA256 digest (`OPS-006`) | **PASS** | `BYTEMOOT_RELEASE_READY=true bash deploy/upgrade.sh --approved --image ghcr.io/techshrr/bytemoot@sha256:700d8533...` created pre-upgrade verified backup, ran `migrate --noinput`, recreated `web`/`notification-worker`/`mail-worker`, executed `nginx -s reload`, and verified HTTPS `/healthz` + `/readyz` (`{"status": "ok"}`) |
| Clean first-time install & duplicate guard (`deploy/install.sh`) | **PASS** | Isolated `bytemoot-drill` installed from immutable GHCR SHA256 digest (`56` migrations, `check --deploy`, `check_local_media_write`, `/healthz` & `/readyz` OK); re-running `install.sh` refused with `PostgreSQL container already exists` |
| Exception automatic rollback (`deploy/upgrade.sh`) | **PASS** | Upgrading `bytemoot-drill` to an incompatible immutable digest failed during `migrate --noinput` before service switch; `upgrade.sh` automatically restored previous `BYTEMOOT_IMAGE` in `.env`, verified services + Nginx reload + `/healthz`/`/readyz`, logged `action=auto-rollback` in `release-history.log`, and exited non-zero (`rc=1`) |
| Explicit `--rollback` (`deploy/upgrade.sh --rollback`) | **PASS** | Verified forward-schema preservation (no reverse migrations), Nginx reload, `/healthz`/`/readyz` OK, and `action=rollback` audit entry |
| Encrypted backup & clean restore (`deploy/backup.sh`, `deploy/restore.sh`, `deploy/offsite-backup.py`) | **PASS** | Plain + `AES-256-CBC` PBKDF2-600000 encrypted bundles verified; wrong passphrase rejected (`bad decrypt`); populated-DB restore refused cleanly (`target database already contains 1 user row(s)`); wiped `bytemoot-drill` restored & verified (`verify_media_objects` `1/1`, `RTO=28s`); `offsite-backup.py` upload/download/SHA-256 tamper rejection verified |

---

## 4. Stage C: Cross-Host Off-Site Disaster Recovery & PITR Acceptance (`OPS-005`, `OPS-012`)

Executed using Stage D's finalized tools across **two independent Ubuntu 24.04.5 LTS hosts** and an
**independent cross-account Cloudflare R2 backup bucket** (`bytemoot-backups`, completely isolated
from the primary media R2 account):

| Stage C Metric / Check | Measured Result | Target / Contract |
|---|---|---|
| Encrypted full DB + media backup duration on Staging VPS #1 | **7s** (`25,376 bytes`, `AES-256-CBC` PBKDF2-600000, `pg_restore` decode + `SHA256SUMS` + decrypt verify) | Verified before upload |
| Cross-account R2 upload & SHA-256 metadata verification (`bytemoot-backups`) | **2s** (`sha256=e5a42fd9...`) | Cross-account isolation (`OPS-005`) |
| Cold GHCR immutable image pull on clean DR VPS #2 | **8s** | Immutable SHA256 digest |
| Cross-account R2 download & SHA-256 verification on clean DR VPS #2 | **2s** (`sha256=e5a42fd9...`) | Zero tampering |
| `deploy/restore.sh` internal RTO (includes cold `postgres:18.6`, `redis:7.4`, `nginx:1.28` pulls, decrypt, `pg_restore`, `migrate --check`, local media restore, `verify_media_objects`, stack start, `/readyz`) | **34s** | — |
| **Total cold-host end-to-end cross-host DR RTO** | **44s** | ≤ 1,800s (30 min) — **PASS** |
| Database & business parity (VPS #2 vs VPS #1) | **100% exact match** (`users`, `social_accounts`, `invitations_count`, `nodes`, `topics_count`, `replies_count`, `security_events_count`, `assets`, `registration_policy=INVITE_ONLY v2`) | Zero drift — **PASS** |
| Media & standalone fault-domain parity | `verify_media_objects` `1/1`; HTTPS `/media/avatars/1/` served `200 image/png` (`nosniff`, `private, no-store`, SHA-256 byte-identical to VPS #1) directly from VPS #2's restored `private_media` volume with **zero dependency on VPS #1 or primary R2** | Fault-domain survival — **PASS** |
| App config & security headers on DR VPS #2 | `check --deploy` 0 errors, `migrate --check` clean, `/healthz` + `/readyz` `200 ok`, HSTS + CSP + `X-Frame-Options: DENY` + `nosniff` | Parity — **PASS** |
| Cross-host PostgreSQL 18 PITR — atomic WAL archive latency (**measured RPO**) | **270ms** (`0.27s`, atomic `cp` + `mv`) | ≤ 300s (5 min) with continuous WAL archiving — **PASS** |
| Cross-host PostgreSQL 18 PITR — download + decrypt + replay + promote (**PITR RTO**) | **4s** (`6,498,256 bytes` encrypted PITR bundle from cross-account `bytemoot-backups`, `recovery_target_time` exact match: pre-target commits present, post-target accidental write excluded) | Exact point-in-time recovery — **PASS** |

---

## 5. Stage E: Security Audit, Credential Rotation Plan & Teardown Plan

### 5.1 Executed Security Audit Results

- **Git history secret scan**: `gitleaks:v8.30.1 git` across all commits — **0 leaks**.
- **CI & release artifacts audit**: Only Trivy reports, image ID, `release-manifest.json`, `SHA256SUMS`, and SPDX SBOM retained — **0 secrets or PII**.
- **Host file permissions (VPS #1 & VPS #2)**: `.env` is `0600 root:root`; `/etc/bytemoot/{secrets,tls,backup-secrets}` are `0700 root:root`; backup secrets & passphrases are `0600 root:root`.
- **Container least privilege & network isolation (VPS #1 & VPS #2)**: `web`, `notification-worker`, and `mail-worker` all run as non-root `uid=100(bytemoot) gid=101(bytemoot)`; PostgreSQL (`5432`), Redis (`6379`), and Gunicorn (`8000`) publish **0 host ports** (strict `internal` Docker network).
- **Container logs & `/tmp` hygiene**: Zero test tokens/passwords/keys found in last 500 log lines across all containers on both VPS #1 and VPS #2; no stranded `/tmp/bytemoot*` files remain.

### 5.2 Test Credential Rotation & Revocation Plan (Pending Owner Authorization)

**Do not execute until the repository owner authorizes cleanup / production cutover:**

1. **GitHub PAT (`read:packages`)**: Revoke the temporary testing PAT used on staging VPS #1 and DR VPS #2; issue a fresh production-only `read:packages` token (or fine-grained token) with an expiration date and rotation reminder.
2. **Google OIDC Client Secret**: Rotate/recreate client secret in Google Cloud Console for production (keep staging & production OAuth apps separate).
3. **GitHub OAuth App Client Secret**: Rotate/recreate client secret in GitHub Developer Settings for production (keep staging & production OAuth apps separate).
4. **SMTPS Mail Credential**: Rotate the testing SMTP account password or issue a dedicated production transactional mail credential (`DKIM`/`SPF`/`DMARC` verified).
5. **Cloudflare R2 Primary Media Keys & API Token (`bytemoot`)**: Revoke the testing API token and access keys; create production-scoped R2 credentials restricted solely to the production media bucket.
6. **Cloudflare R2 Cross-Account Backup Keys (`bytemoot-backups`)**: Rotate the testing access keys after deleting Stage C drill archives; create dedicated production write-only (source host) and read-only (DR restore) keys if desired, plus a freshly generated offline-stored backup encryption passphrase (`>= 32` random bytes).
7. **Host Root Passwords & Temporary SSH Key**: Destroy temporary VPS #1 and VPS #2 (or rotate root passwords and remove the temporary `private/staging_key` SSH key pair completely from local disk and servers).
8. **Application Secrets (`/etc/bytemoot/secrets/*`)**: Generate fresh, independent production `db_password`, `redis_password`, `django_secret_key` (`>= 50` chars), `invitation_code_key` (`>= 32` bytes), and `invitation_email_key` (`>= 32` bytes) on the production host; never reuse staging secret files.

### 5.3 Test Data Cleanup & Temporary Server Teardown Plan (Pending Owner Authorization)

1. Delete temporary Stage C drill objects under `stage-c/` in cross-account R2 bucket `bytemoot-backups` and temporary staging avatar object(s) in primary R2 bucket `bytemoot`.
2. Stop and wipe Docker stacks + `/etc/bytemoot` + `/opt/bytemoot` + `/root/.docker/config.json` on temporary Staging VPS #1 and DR VPS #2, then destroy both temporary VPS instances in the cloud console.
3. Delete local gitignored `private/staging_key*` and `private/release-evidence-*` temporary files after production cutover.

---

## 6. P6 Production Release Readiness & Deployment Plan (Awaiting Owner Authorization)

Production deployment is **NOT executed** until the repository owner explicitly approves:
1. Freeze the final release candidate tag on `main` after Stage E merges, run `.github/workflows/release-image.yml`, and verify all 3 CI workflows + release workflow are green.
2. Confirm consistency between the frozen GHCR `@sha256` digest, `release-manifest.json`, `deploy/install.sh` / `deploy/upgrade.sh` / `deploy/restore.sh`, and rollback target digest.
3. Provision the target production VPS (Ubuntu 24.04 LTS, firewall allowing only SSH + Cloudflare/TLS 443, freshly rotated production secrets in `/etc/bytemoot/secrets` & `/etc/bytemoot/tls`, isolated cross-account backup secrets in `/etc/bytemoot/backup-secrets`).
4. Execute `scripts/preflight.sh .env` and `BYTEMOOT_RELEASE_READY=true bash deploy/install.sh --approved --env-file .env`, bootstrap the initial superuser, configure `RegistrationPolicy` (starts fail-closed in `CLOSED`), schedule automated encrypted off-site backups + continuous WAL archiving + Prometheus `check_outbox` textfile collector, and run post-deploy smoke checks (`/healthz`, `/readyz`, TLS headers, OAuth/SMTP/R2).
5. **Rollback Plan**: Retain the previous known-good GHCR `@sha256` digest and pre-upgrade verified encrypted backup; roll back application releases via `BYTEMOOT_RELEASE_READY=true bash deploy/upgrade.sh --approved --rollback --image <previous-digest>` (preserving DB schema) or execute full disaster recovery via `deploy/restore.sh`.
