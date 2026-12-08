# ByteMoot Verification, Security Audit, and Release Readiness Report

Official repository: https://github.com/Techshrr/bytemoot

## 0.0 Dual-Host Live Staging, UI Redesign & Cross-Host DR Re-Verification (`feat/ui-vercel-geek` @ `c8995d3`, PR #8 — 2026-12-06)

Executed live deployment, UI experience seeding, and cross-host off-site disaster recovery drills across two fresh Ubuntu 24.04.5 LTS hosts (Source VPS #1: `202.182.108.7`; Clean DR VPS #2: `45.76.194.175`) and Cloudflare R2 (`bytemoot-backups`) on branch `feat/ui-vercel-geek` (Draft PR [#8](https://github.com/Techshrr/bytemoot/pull/8), stacked on `fix/rc4-audit-remediation`; NOT merged into `main`, NOT tagged `v1.0.0-rc.4`).

### 0.0.1 Automated UI, Schema & CI Gates (`c8995d3`)

| Gate | Result | Measured Evidence |
|---|---|---|
| Vercel `DESIGN.md` × Geek Forum UI (Phases 1–3) + ADR-025 | **PASS** | `Topic.Kind` (8 values) & `Topic.ResolutionStatus` (4 values) + migrations `0006`/`0007` + pure system font stack (zero licensed fonts, `default-src 'self'` CSP intact) + 18 Playwright screenshots reviewed across Chromium/Firefox/WebKit |
| Specification baseline check | **PASS** | Run `47678271755` (`13s`) — 28 docs; 25 tables; 209 fields (incl. ADR-025); 76 tracked test cases |
| Docker infrastructure static checks | **PASS** | Run `47678271775` (`15s`) — `check_docker_structure.py`, `promtool test rules`, `bash -n`, `check_compose_network.py --tls --oauth --mail --r2 --pitr` |
| Application foundation & 3-engine E2E | **PASS** | Run `47678271751` (`2m47s`) — full pytest suite (PG 18 + Redis 7.4, incl. ADR-025 & `scheduled-backup.sh` regression tests) + Docker production build + isolated restore/PITR drills + `gitleaks` + `pip-audit` + Trivy `os,library` + 3-engine Playwright E2E ALL PASS |

### 0.0.2 Live Operational Bugs Caught & Fixed During Staging/DR

1. **`a30ae2d` (`deploy/scheduled-backup.sh`)**: Passed `--out` instead of `--output-dir` to `deploy/backup.sh`; fixed to pass `--output-dir` with an isolated run temp directory.
2. **`d7057a6` (`compose.pitr.yaml`, `deploy/pg-archive-wal.sh`)**: Inline multi-line `archive_command` triggered Docker Compose variable expansion (`$dst`/`$tmp` empty) and `initdb` quote syntax failure, and `wal_spool` defaulted to `root:root` blocking UID `999`; extracted `deploy/pg-archive-wal.sh` (mode `0755`) and added UID/GID `999:999` directory initialization in Postgres entrypoint.
3. **`c8995d3` (`deploy/scheduled-backup.sh`)**: Redundantly called `offsite-backup.py upload` on `.sha256` (rejected by `BMENC1` upload guard because `offsite-backup.py upload` already generates and uploads `${key}.sha256` internally), and fixed local cleanup glob from `${PROJECT}-` to `bytemoot-${PROJECT}-`; regression test added to `tests/test_deploy_scripts.py`.

### 0.0.3 Live Dual-Host Measurements & Honest Boundaries (`OPS-001`, `OPS-005`, `OPS-006`, `OPS-012`, `STORE-002`)

| Test ID | Outcome | Measured Results & Scope |
|---|---|---|
| `OPS-005` | **PASS** | **Low-traffic real WAL RPO = `89s`** (`<= 300s` budget; active segment `000000010000000000000008.enc` archived & uploaded automatically via `archive_timeout=180` + `pg-archive-wal.sh` + `wal-archiver` with **zero** manual `pg_switch_wal()`; `bytemoot-wal-archive.prom`: `pending=0`, `consecutive_failures=0`, `last_duration_seconds=1.392`, `uploaded_total=9`). **Cross-host AEAD PITR RTO = `34s`** on clean VPS #2 (decrypted `base.tar.gz.enc` + 9 WAL `.enc` segments with per-segment `--expect-wal-name` AAD verification -> PG 18.6 recovery to `2026-12-06 17:13:56.347311+00`: `LIVE-PITR-KEEP` count=`1`, post-target `LIVE-PITR-MISTAKE` count=`0`). |
| `OPS-012` | **PASS** | `deploy/scheduled-backup.sh .env.staging` completed (`exit=0`, `9s`, `30,120 bytes` `BMENC1` archive uploaded + R2 `prune` retention + Prometheus metrics updated). Cross-host VPS #2 `BMENC1` AES-256-GCM decrypt + `SHA256SUMS` (`6/6`) + `backup-metadata.json` cross-check PASS; 1-byte ciphertext tamper w/ recomputed `.sha256` rejected (`AEAD authentication failed at chunk 0`); cross-project replay rejected (`Backup project mismatch`). Empty-DB (`accounts_user=0`) `pg_restore` + `migrate --check` + `verify_media_objects` (`2/2`) + live HTTPS `/t/1` (`200`) & `/media/avatars/1/` byte-identical SHA-256 (`1801d225...`) completed in **DR RTO = `23s`**. *(Disclosure: VPS #2 used source-built `bytemoot:rc4-ui` because GHCR package is currently Private.)* |
| `STORE-002` | **PASS** | VPS #1 `verify_media_objects` (`2/0`), `copy_media_objects --to-local --apply` (`2/0`), `copy_media_objects --backup-directory --apply` (`2/0`, exact SHA-256), HTTPS `/media/avatars/1/` & `/media/attachments/2/` (`200 image/png`, `nosniff`, `private, no-store`). On VPS #2, deleted test R2 object `avatar/408d88ba2d434d4e83f7cd25e1b4a24c` -> `verify_media_objects` flagged `missing 1` -> `PrivateLocalStorage -> copy_media_objects --apply` (core path of `restore.sh --restore-media-to-r2`) restored exact bytes (`d2fc236a...`, `Checked 3; missing 0`). *(Disclosure: temporary test shared `bytemoot-backups` bucket; P6 production must isolate media and cross-account backup buckets.)* |
| `OPS-001` | **`BLOCKED` (Partial Live PASS)** | Live self-signed HTTPS on `202.182.108.7` verified `200` routes (`/`, `/nodes`, `/go/trade`, `/t/1`, `/u/1`, `/accounts/login/`, `/robots.txt`, `/healthz`, `/readyz`), `404` (`/accounts/signup/` under `CLOSED`, `/sitemap.xml` under default indexing off), `301` legacy redirects (`/topics/1/ -> /t/1`, `/nodes/trade/ -> /go/trade`), HSTS/CSP/X-Frame-Options/`nosniff`/Referrer-Policy, `Secure; HttpOnly; SameSite=Lax` cookies, and cross-host spoofed `X-Forwarded-For` burst on `/search/?q=yabs` returning **`HTTP 429`** on request `#31`. **Remains `BLOCKED`** solely for real staging domain + live Google OIDC / GitHub OAuth callbacks + SMTPS delivery. |
| `OPS-006` | **`BLOCKED`** | `deploy/install.sh` / `deploy/upgrade.sh` / `deploy/scheduled-backup.sh` unit guards pass (`tests/test_deploy_scripts.py`), but live immutable GHCR digest `upgrade.sh` / `--rollback` is **blocked** on VPS #2 because the GHCR package is Private (`unauthorized` on anonymous pull) and `v1.0.0-rc.4` tag has not yet been issued. |

---

## 0. RC.4 Audit Remediation Verification (`fix/rc4-audit-remediation` @ `f6ad216`, PR #7 — 2026-12-02)

Following the independent RC.3 engineering audit (`AUDIT-REPORT-RC3.md`, `NO-GO`), all 6
blockers (`F-01`–`F-06`), 12 pre-release fixes (`F-07`–`F-09`, `F-11`–`F-19`), 5 approved
related items (`F-20`, `F-23`–`F-26`), and scoped sub-items (`F-10` shared rate-limit/IP
module, `F-22` SQL/perf assertions) were implemented on branch `fix/rc4-audit-remediation`
(Draft PR [#7](https://github.com/Techshrr/bytemoot/pull/7), held for independent diff audit;
NOT merged, NOT tagged `v1.0.0-rc.4`, NOT deployed to production).

### 0.1 Verified Automated & CI Gates on Commit `f6ad216`

| Gate | Result | Exact Run / Measured Evidence |
|---|---|---|
| Specification baseline check (`scripts/check_spec.py`, `schema/generate_schema.py`) | **PASS** | Run `46958671367` (`13s`) — 28 docs; 25 tables (24+ADR-022); 207 fields (204+ADR-022/023); 76 tracked test cases |
| Docker infrastructure, `promtool`, & PITR network isolation | **PASS** | Run `46958671400` (`22s`) — `check_docker_structure.py`, `promtool test rules outbox.rules.test.yaml backup.rules.test.yaml`, `bash -n scripts/*.sh deploy/*.sh`, `check_compose_network.py --tls --oauth --mail --r2 --pitr` |
| Secret scan (`gitleaks:v8.30.1 dir` + `git` full history) | **PASS** | Run `46958671410` (job `143740123728`) — `dir /source`: **no leaks found**; `git /source`: **no leaks found** |
| Python runtime dependency audit (`pip-audit==2.10.1`) | **PASS** | Run `46958671410` — **No known vulnerabilities found** |
| Django lint, system check & migration drift check | **PASS** | Run `46958671410` — `ruff check .`, `manage.py check`, `makemigrations --check --dry-run` clean |
| Full pytest suite on PostgreSQL 18 + Redis 7.4 | **PASS** | Run `46958671410` — **252 passed, 4 skipped in 24.37s** (includes 100-way email & OAuth invite/policy concurrency, real Redis IPv6 `/64` multi-dim rate limits, `SEC-003`, `AUTH-022..025/029`, `SEC-009` avatar+attachment, `BMENC1` boundary/CLI suite, WAL archiver daemon, and SQL query count ceilings) |
| Isolated PostgreSQL logical restore & PITR drills | **PASS** | Run `46958671410` — Logical restore drill **PASS (`6.86s`)**; PITR drill **PASS (`0.36s`)** |
| Production image Trivy 0.76.2 scan (`--pkg-types os,library`) | **PASS (OS time-boxed exception)** | Run `46958671410` — Python libraries: **0 HIGH / 0 CRITICAL** (unused base-image `pip`/`setuptools`/`ensurepip` stripped in `Dockerfile`); OS packages: **0 CRITICAL / 0 fixable HIGH** (same 13 upstream unfixed Debian trixie HIGH CVEs in `.trivyignore.yaml`, unchanged expiry `2027-01-15`) |
| Committed 3-engine Playwright E2E (`tests/e2e/run_playwright_e2e.cjs`) | **PASS** | Run `46958671410` (job `143740123355`, `2m32s`) — **Chromium, Firefox, WebKit ALL PASS** across 1280 Light/Dark, 375px, 320px, dark primary button contrast >= 4.5:1, zero console/CSP/HTTP errors, zero overflow, ADR-009 routes + 301 redirects, JS-enabled & JS-disabled flows |
| Local non-DB verification (Windows host, Docker Desktop stopped) | **PASS** | `pytest tests/test_client_address.py tests/test_backup_crypto.py tests/test_wal_archiver.py tests/test_deploy_scripts.py tests/test_discussion_markdown.py` all passed; `ruff check .`, `check_spec.py`, `generate_schema.py`, `check_docker_structure.py` passed |

### 0.2 Test Register Summary (`quality/TEST-REGISTER.csv`, 76 cases — No Silent Carryover)

- **`PASS` (72/76)**: 69 verified on `f6ad216@fix/rc4-audit-remediation` + updated live/CI coverage on `c8995d3@feat/ui-vercel-geek` (`OPS-005`, `OPS-012`, `STORE-002` promoted to `PASS` via live dual-host execution on `202.182.108.7` and `45.76.194.175`; see §0.0 above).
- **`BLOCKED` (2/76 — `OPS-001`, `OPS-006`)**: `OPS-001` self-signed HTTPS/headers/cookies/ADR-009/rate-limits passed live on `202.182.108.7`, remaining blocked only for public domain + live Google/GitHub OAuth + SMTPS credentials; `OPS-006` blocked because GHCR package is currently Private (`unauthorized` on anonymous pull) and `v1.0.0-rc.4` tag is not yet issued.
- **`NOT_RUN` (2/76 — `OPS-007`, `SRCH-001`)**: Opt-in 10k/100k synthetic benchmark suites were not re-run on `c8995d3` (regular SQL query-count regression ceilings passed in CI).

### 0.3 Immutable Historical Release Archive (Preserved Unmodified)

- `v1.0.0-rc.1`: `ghcr.io/techshrr/bytemoot@sha256:700d8533000d4841596aa430192295213e296aea45edc05d3c36f4ce05fa9e90`
- `v1.0.0-rc.2`: `ghcr.io/techshrr/bytemoot@sha256:fe293a1d356e17911ef9b13a73514702f7a0e29209f5e6f8c0929a21f459d65d` (Stage C pre-AEAD historical candidate)
- `v1.0.0-rc.3` (frozen commit `b386ceb96bf53dd16e0bc8bb5d9deafd286eca9c`, audited `NO-GO` in `AUDIT-REPORT-RC3.md`): `ghcr.io/techshrr/bytemoot@sha256:9b33989ed0f2fc1c7e3ebdac2b0f55c39e997ae0b98d861bc6688e71cfeb982f`

---

## Historical Baseline — Pre-Audit RC.1–RC.3 Evidence (2026-11-27, Preserved for Audit Trail)

> **Audit note (`F-09`):** The sections below preserve the historical 2026-11-27 verification log
> executed prior to the RC.3 independent audit (where staging SMTP hostname was redacted and
> 4 missing schema indexes + production continuous WAL archiving gaps were subsequently identified
> and remediated in RC.4 above). They do **not** substitute for RC.4 live re-verification.

## Scope and honesty boundary

This historical section records commands, CI runs, GHCR image builds, live staging integrations,
cross-host off-site disaster recovery drills, and security audits executed against RC.1–RC.3
(Python 3.13.17, Django 5.2.18, PostgreSQL 18.6, Redis 7.4, Nginx 1.28, `django-allauth` 65.21.0).

**Production release gate (P6):** No production deployment has been executed. Temporary test VPS
instances were subsequently destroyed by the owner; production cutover remains explicitly gated
on repository owner authorization per `AGENTS.md`.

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
| Full pytest suite (PG 18 + Redis 7.4) | **PASS** | `pytest -q` — **228 passed, 4 skipped** (4 opt-in benchmark tests; includes `tests/test_deploy_scripts.py`, `tests/test_backup_crypto.py` BMENC1 AEAD suite, and `AUTH-033` `tests/accounts/test_allauth_migration_stability.py`) |
| `BMENC1` AES-256-GCM AEAD 1 GiB streaming & security suite | **PASS** | `BYTEMOOT_LARGE_CRYPTO_TEST=1 pytest tests/test_backup_crypto.py -v -s` — 15/15 PASS: empty/single/exact-boundary/multi-chunk roundtrips, fresh CSPRNG salt/nonce, wrong/weak passphrase rejection, header/ciphertext/128-bit tag bit-flips, chunk reorder/dup/delete/truncation/cross-backup substitution/trailing injection, DoS header/chunk bounds, legacy OpenSSL CBC (`Salted__`) rejection with zero downgrade, forged ciphertext + matching `.sha256` rejection, stale/cross-project replay rejection, `ENOSPC`/interrupt cleanup, `safe-extract` anti-traversal/no-symlink check; **1 GiB streaming**: `enc=4.48s (228.5 MiB/s)`, `dec=5.02s (204.2 MiB/s)`, `peak_heap=5.02 MiB` |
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
| Live SMTPS delivery (port 465 implicit SSL) | **PASS (historical RC.1 staging)** | `mail-worker` delivered live test email via `<redacted-staging-smtp-host>:465` (`EMAIL_USE_SSL`, `send_mail` returned `1`) |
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

### 4.1 Current Mandatory P6 Gate — `BMENC1` AES-256-GCM (AEAD) Re-Acceptance (2026-11-27)

Following security review, all encrypted backup, WAL archiving, and PITR tools were upgraded from
unauthenticated OpenSSL `AES-256-CBC` to **`BMENC1` chunked streaming `AES-256-GCM` (AEAD)** using
locked `cryptography==50.0.2` (`AESGCM` + `PBKDF2-HMAC-SHA256` 600,000 iterations; full binary
specification in [31-BACKUP-AUTHENTICATED-ENCRYPTION-SPEC.md](31-BACKUP-AUTHENTICATED-ENCRYPTION-SPEC.md)).
All affected Stage C/D tests (`OPS-005`, `OPS-006`, `OPS-012`) were **re-executed end-to-end**
across two independent Ubuntu 24.04.5 LTS hosts and the independent cross-account Cloudflare R2
backup bucket (`bytemoot-backups`):

| AEAD Re-Acceptance Gate / Metric | Measured Result | Target / Security Contract |
|---|---|---|
| Full DB + media `BMENC1` AEAD backup (`deploy/backup.sh`) on Staging VPS #1 | **8.30s** (`8,298ms`, `25,726 bytes`, `backup_id=7289e5aa-...`, AEAD verify passed) | Authenticated before upload — **PASS** |
| Cross-account R2 upload (`deploy/offsite-backup.py upload`, `bytemoot-backups`) | **2.28s** (`2,276ms`, `aead_format=BMENC1` verified, legacy CBC refused) | Cross-account isolation — **PASS** |
| Live malicious tamper test #1: flipped ciphertext byte + **recomputed matching `.sha256`** | `.sha256` matched; `deploy/restore.sh` **REJECTED** (`AEAD authentication failed at chunk 0`, 0 extraction, 0 DB writes) | Compromised bucket tamper defense — **PASS** |
| Live malicious tamper test #2: legacy OpenSSL CBC (`Salted__`) archive | `deploy/restore.sh` **REJECTED** (`LegacyFormatError`, zero automatic downgrade) | No CBC downgrade — **PASS** |
| Live replay defense test #3: cross-project backup (`--expect-source-project bytemoot-prod` vs `bytemoot-staging`) | `deploy/restore.sh` **REJECTED** (`Backup project mismatch`) | Identity binding — **PASS** |
| Clean cross-host AEAD download (`bytemoot-backups` → VPS #2) | **1.65s** (`1,651ms`) | Transport integrity — **PASS** |
| Clean cross-host `deploy/restore.sh` (AEAD decrypt + `safe-extract` + identity cross-check + `pg_restore` + `migrate --check` + local media restore + `verify_media_objects` 1/1 + stack start + `/readyz`) | **26.87s** (`26,866ms`; total warm-image cross-host DR RTO **28.52s**; cold-host with base image pulls **44s**) | ≤ 1,800s (30 min) — **PASS** |
| Database, media & HTTPS parity (VPS #2 vs VPS #1) | **100% exact JSON match** across all tables + `verify_media_objects` `1/1` + HTTPS `/media/avatars/1/` byte-identical SHA-256 from VPS #2 local DR media | Zero drift — **PASS** |
| RPO Breakdown — Step 1: PostgreSQL local atomic WAL archive (`PG_LOCAL_WAL_ARCHIVE_MS`) | **197ms** (`0.20s`, 16 MiB WAL segment) | Local durability — **PASS** |
| RPO Breakdown — Step 2: Per-segment `BMENC1` AEAD encryption (`deploy/wal-archive.sh`, `LOCAL_WAL_AEAD_ARCHIVE_MS`) | **367ms** (`0.37s`, 16 MiB WAL segment) | Authenticated WAL — **PASS** |
| RPO Breakdown — Step 3: Cross-account R2 WAL persistence (`OFFSITE_WAL_PERSIST_MS`) | **2,874ms** (`2.87s`, `16,777,739 bytes` uploaded & verified) | **Total off-site WAL RPO = 3.44s** (≤ 300s target) — **PASS** |
| Cross-host AEAD PITR RTO (`deploy/pitr-backup.sh extract` + `deploy/wal-archive.sh restore` + PG 18.6 recovery & promote) | **5.69s** (`5,690ms`); individual AEAD WAL segment matched bundled WAL byte-for-byte; pre-target commits recovered, post-target write excluded | Exact authenticated PITR — **PASS** |

### 4.2 Historical Baseline — Initial Stage C CBC Drill (Preserved for Audit Trail; Superseded by §4.1)

Executed earlier on 2026-11-27 prior to the AEAD upgrade across the same two independent VPSs and
cross-account R2 bucket (historical evidence preserved; **superseded by §4.1 AEAD re-acceptance**):

| Stage C Historical Metric (Pre-AEAD CBC) | Measured Result | Notes |
|---|---|---|
| Encrypted full DB + media backup (OpenSSL CBC) + R2 upload | **7s** + **2s** | Replaced by `BMENC1` AEAD in §4.1 |
| Cold-host end-to-end DR RTO (including cold GHCR + PG + Redis + Nginx image pulls) | **44s** (`8s` GHCR pull + `2s` R2 download + `34s` `restore.sh`) | Establishes cold-image-pull overhead (~15s) |
| Cross-host PG 18 PITR (pre-AEAD) | WAL local **270ms**, recovery **4s** | Replaced by AEAD WAL + PITR in §4.1 |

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
