# ByteMoot Local Verification Report — 2026-11-26

Official repository: https://github.com/Techshrr/bytemoot

## Scope and honesty boundary

This report records actual commands executed locally on Windows 11 with Python 3.13.17, Django 5.2.18,
PostgreSQL 18.6, Redis 7.4, Docker Desktop, and Playwright (Chromium, Firefox, WebKit) against the
working tree on branch `codex/m2-registration-core`.

This is **not** a production release sign-off. Real external staging HTTPS, live Google OIDC /
GitHub OAuth callbacks, external SMTP deliverability, live Cloudflare R2 bucket integration, clean
VPS off-site PITR, and explicit owner production deployment approval remain required before P6.

## Summary of executed gates

| Gate | Result | Command / Observed Output |
|---|---|---|
| Ruff lint | **PASS** | `ruff check .` — All checks passed |
| Spec baseline check | **PASS** | `python scripts/check_spec.py` — 28 docs; 24 tables; 204 fields; 76 test cases |
| Schema parity check | **PASS** | All 24 canonical tables (204 fields) present with 0 missing fields + 2 ADR additions (`nodes_node_slug_alias`, `accounts_user.session_revision`) |
| Docker structure & release guards | **PASS** | `python scripts/check_docker_structure.py` — PASS |
| Django system & deploy checks | **PASS** | `manage.py check --settings=config.settings.test` (0 issues); `check --deploy --settings=config.settings.production` (only expected `security.W021` HSTS preload warning) |
| Migration drift | **PASS** | `manage.py makemigrations --check --dry-run` — No changes detected |
| Production Compose network & overlay isolation | **PASS** | `scripts/check_compose_network.py` passed on base prod and combined `--tls --mail --r2 --oauth` overlays |
| Full pytest suite (PG 18 + Redis 7.4) | **PASS** | `pytest -q` — **208 passed, 4 skipped** (4 opt-in benchmark tests) |
| Search performance baseline (`SRCH-001`) | **PASS** | `BYTEMOOT_SEARCH_BENCH=1 pytest tests/test_search_performance.py -s` — 10,000 topics, 4 concurrent clients, 96 queries: `p50=265.70ms`, `p95=390.47ms`, `p99=431.73ms` (`标记词` p95 `315.66ms`, `IPv6 双栈` p95 `412.27ms`, `probe-09137` p95 `297.34ms`, miss p95 `162.29ms`) |
| Community performance baseline (`OPS-007`) | **PASS** | `BYTEMOOT_COMMUNITY_BENCH=1 pytest tests/test_community_performance.py -s` — 0% error rate across 1k / 10k / 100k topics (100 replies, 4 clients, 80 reqs): at 100k topics Home `4 SQL`, `p50=173.61ms`, `p95=218.36ms`; Topic `5 SQL`, `p50=132.73ms`, `p95=206.84ms` (cold markdown max `68.99ms`, peak traced Python alloc `346 KB`) |
| Container build & local media write | **PASS** | `docker build --target development --tag bytemoot:ci .`, Django 5.2.18 verified, `check_local_media_write` passed |
| Logical PostgreSQL restore drill | **PASS** | `python scripts/drill_database_restore.py --image bytemoot:ci` — 56 migrations applied cleanly, active media verified, damaged fixture rejected, completed in **24.38s** |
| PostgreSQL PITR drill | **PASS** | `python scripts/drill_pitr.py` — base backup verified, WAL archived in **0.60s**, recovery completed in **1.73s** with pre-target row present and post-target row excluded |
| Secret scan (clean repo checkout) | **PASS** | `gitleaks:v8.30.1 dir --redact=100` on non-ignored repository files (1.24 MB) — **0 leaks found** |
| Python runtime dependency audit | **PASS** | `pip-audit==2.10.1 --disable-pip --no-deps` against locked `uv.lock` runtime export — **No known vulnerabilities found** |
| Production image OS scan (Trivy 0.76.2) | **PASS (with time-boxed exception)** | Fresh `--no-cache-filter production` build (Debian 13.8, 87 pkgs): **0 CRITICAL**, **0 fixable HIGH**. 13 unique upstream unfixed Debian trixie HIGH CVEs (53 subpackage rows) have owner-approved time-boxed exceptions in `.trivyignore.yaml` expiring `2027-01-15`; full unignored scan is still retained in CI artifact `production-image-os-scan`. |
| Cross-browser E2E (Chromium / Firefox / WebKit) | **PASS** | Verified with JS enabled (login + Tab `#id_email` focus, Markdown preview sanitization, HTMX bookmark/follow swap, floor quote reply, revisions, public profile, report/hide/404/search exclusion, 320/375/1280px zero overflow, 0 console errors) and with JS disabled (full form fallback, private `no-store`, logout redirect) |

## Live staging verification (Ubuntu 24.04 VPS + Cloudflare HTTPS — 2026-11-26)

Executed on a clean temporary Ubuntu 24.04.5 LTS staging host behind Cloudflare TLS with real test
credentials (no secrets, passwords, emails, or provider subjects recorded in repository files):

| Staging Gate | Result | Sanitized Evidence |
|---|---|---|
| Public HTTPS, cookies & security headers (`OPS-001`) | **PASS** | `/healthz`, `/readyz`, `/`, `/robots.txt`, `/static/web/site.css`, `/accounts/login/` returned `200`; `/accounts/signup/` returned `404` under default `CLOSED`; HSTS, CSP, `X-Robots-Tag: noindex, nofollow`, `X-Frame-Options: DENY`, `nosniff`, `private, no-store`, and `Secure`/`HttpOnly` `csrftoken` verified through Cloudflare edge |
| Live Google OIDC & GitHub OAuth under `INVITE_ONLY` (`OPS-001`) | **PASS** | `check_oauth_callbacks` verified; live browser flows rejected both Google and GitHub without an invite (`400` callback, 0 accounts created) and succeeded with 1-use invites (`302` callback -> signed-in); DB audit confirmed `USERS_BY_ORIGIN={'GOOGLE': 1, 'GITHUB': 1}`, `SOCIAL_PROVIDERS_LINKED={'google': 1, 'github': 1}`, `PERSISTED_SOCIAL_TOKENS=0`, `Invitation.uses == Redemption` (`1/1` each), `LOGIN_SUCCEEDED=2`, `OutboxEvent=['DONE', 'DONE']`. Caught and fixed browser `form-action` CSP blocking external OAuth 302 redirects (narrowly scoped to `oauth-start`/`oauth-connect`). |
| Live SMTPS delivery (port 465 SSL) | **PASS** | Caught and added implicit SSL support for SMTP port 465 (`EMAIL_USE_SSL`); `mail-worker` delivered a live test email via `mail.idcli.com:465` (`send_mail` returned `1`). |
| Live Cloudflare R2 private bucket (`STORE-002`) | **PASS** | `PrivateR2Storage` uploaded PNG avatar to private R2 bucket, `verify_media_objects` passed (`Checked 1; missing 0; mismatched 0; unreadable 0`), public HTTPS `/media/avatars/<id>/` served `image/png` with `nosniff` + `private, no-store`, and both `copy_media_objects --to-local --apply` and `--backup-directory --apply` succeeded (`1/1`, 0 failed). |
| Staging image upgrade & rollback (`OPS-006`) | **PASS** | Upgraded `web` + `notification-worker` + `nginx -s reload` -> `/readyz` `ok`; rolled back to previous tag + `nginx -s reload` -> `/readyz` `ok`. |
| Clean VPS backup, logical restore & PITR | **PASS** | Live `pg_dump` + `export_media_manifest` succeeded; isolated VPS restore + media verification passed in **10.90s**; PITR WAL archived in **0.24s** and recovered in **0.85s**. |

## Remaining external / owner-gated items

- **Off-site backup storage & second-VPS cross-host PITR (`OPS-005`, `OPS-012`)**: Local and staging-VPS PITR passed (`0.85s`), while cross-host recovery from off-site encrypted backup storage into a separate empty VPS remains pending production backup bucket setup.
- **Future dependency upgrade check (`AUTH-033`)**: Executed when upgrading `django-allauth` beyond `65.21.0`.
- **M4 release automation & Production release (P6)**: `deploy/install.sh`, `deploy/upgrade.sh`, `deploy/backup.sh`, and `.github/workflows/release-image.yml` remain intentionally fail-closed until all release gates clear and the repository owner grants explicit approval (after rotating all temporary staging credentials).
