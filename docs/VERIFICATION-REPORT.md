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

## Remaining external / owner-gated items

- **Staging OAuth & HTTPS (`OPS-001`)**: Requires staging domain + live Google/GitHub test OAuth apps.
- **External SMTP & Cloudflare R2**: Requires staging SMTP provider and live private R2 bucket.
- **Off-site backup & clean VPS PITR (`OPS-005`, `OPS-012`)**: Requires staging/target VPS and off-site backup storage.
- **Release rollback & future dependency upgrades (`OPS-006`, `AUTH-033`)**: Executed when staging has a prior release / on future `django-allauth` upgrades.
- **Production release (P6)**: `deploy/install.sh` and `deploy/upgrade.sh` remain intentionally fail-closed until all release gates clear and the repository owner grants explicit approval.
