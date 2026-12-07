# ByteMoot

> Official repository: https://github.com/Techshrr/bytemoot

[中文说明与设计索引](README.zh-CN.md)

ByteMoot is a technical discussion community built on Python 3.13, Django 5.2 LTS,
PostgreSQL 18, and Redis 7.4. The repository contains its v1.0.1 design baseline and full
modular-monolith implementation: custom `User`, unified `RegistrationService` invitation gate,
Google OIDC / GitHub OAuth, community/moderation/search/media modules, canonical ADR-009 URLs
(`/nodes`, `/go/<slug>`, `/t/<id>`, `/u/<id>`), V2EX-first SSR UI with progressive HTMX
enhancement, guarded GHCR SHA256 release workflow, continuous BMENC1 AES-256-GCM WAL archiving
(`compose.pitr.yaml`), scheduled encrypted off-site R2 backups, and non-destructive
install/upgrade/restore scripts.

> **Release status:** Following the independent RC.3 engineering audit (`AUDIT-REPORT-RC3.md`),
> targeted remediation for the approved RC.4 scope is under review on `fix/rc4-audit-remediation`.
> Automated CI/security/E2E gates are tracked in [VERIFICATION-REPORT.md](docs/VERIFICATION-REPORT.md)
> and [TEST-REGISTER.csv](quality/TEST-REGISTER.csv); live-host / third-party re-verification rows
> remain explicitly marked `BLOCKED`/`NOT_RUN` until temporary verification hosts are provisioned.
> **P6 production deployment remains strictly gated on repository owner approval.**

## Implemented

- Python 3.13 / Django 5.2 LTS project with uv-locked dependencies and pinned upstream image digests.
- Custom `accounts.User` and PostgreSQL 18 schema covering 25 domain tables / 207 fields
  (24 canonical tables + ADR-022 `nodes_node_slug_alias` + ADR-023 `accounts_user.session_revision`).
- Separate development, test, staging, and production settings with secret-file support,
  trusted reverse-proxy chain validation (`DJANGO_TRUSTED_CLIENT_IP_PROXIES`), and pooled
  multi-dimensional Redis rate limiting (IPv6 `/64`, account, email).
- Server-rendered V2EX-first UI, canonical ADR-009 routes (`/nodes`, `/go/<slug>`, `/t/<id>`, `/u/<id>`),
  `/healthz` liveness, `/readyz` readiness, and committed 3-engine Playwright E2E regression tests.
- Continuous production WAL archiving (`compose.pitr.yaml`, `deploy/wal-archiver-daemon.py`),
  scheduled BMENC1 AES-256-GCM encrypted R2 backup/pruning (`deploy/scheduled-backup.sh`),
  and Prometheus alert rules (`deploy/monitoring/outbox.rules.yaml`, `deploy/monitoring/backup.rules.yaml`).
- Hardened GitHub Actions CI (`spec-check`, `docker-structure`, `application` incl. 100-way
  email+OAuth concurrency, restore/PITR drills, `gitleaks git`, Trivy `os,library`, and
  3-engine Playwright E2E) plus guarded GHCR release workflow (`release-image.yml`).

M2a adds a database registration policy, invitation issue/revoke/redemption services,
atomic email account creation and transactional outbox records. OPEN ignores invitation
codes; INVITE_ONLY consumes one in the account transaction. The default is CLOSED.
See [M2a implementation and verification](docs/M2-CORE.md).

An internal email verification service can activate pending email registrations using
a signed token valid for 24 hours. Confirmation updates the account and its primary
email in one transaction and works even when new registrations are closed.

The email confirmation page accepts a link ending in `/accounts/verify-email/#token=<token>`
or a manually entered token. The account is activated only after form submission.

The verification worker delivers confirmation emails from queued registration events.
Configure `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD_FILE` and
`SMTP_FROM_EMAIL`, then run `python manage.py run_verification_worker --origin https://your-site.example`
in an SMTP-enabled environment. The worker retries failed deliveries and recovers expired
leases. SMTP can deliver duplicates after a process failure. Links only activate an account once.
For Compose, add the optional `compose.mail.yaml` overlay and set
`BYTEMOOT_PUBLIC_ORIGIN` plus the SMTP host, user and sender. The overlay mounts
`smtp_password` from the Compose secrets directory. Start `mail-worker` after migrations.

Email signup is available at `/accounts/signup/` when the database policy enables it.
It defaults to closed. Signup submissions require CSRF protection and a Redis rate budget.

Active accounts can sign in with their email and password at `/accounts/login/`,
including when signup is closed. Pending accounts must confirm their primary email first.
Members may export selected account data or close their account. Administrators can
preview profile identifier removal for a reviewed closed account with
`python manage.py scrub_closed_profile USER_ID --actor OPERATOR --reason REVIEW_REFERENCE`.
Adding `--apply` removes account and profile identifiers and retires the avatar.
Post content, moderation records and backups require separate review.
Preview expired account security events with `python manage.py purge_expired_security_events`.
The `--apply` option removes one batch, controlled by `--limit`.
Run `python manage.py check_media_orphans` to report storage objects older than 24 hours
that have no media asset record. The command only inventories objects.
Use `python manage.py set_account_suspension USERNAME suspend --actor OPERATOR --reason REASON`
to suspend an ordinary account. Use `restore` to allow fresh sign-ins. Both actions require
an active superuser and are audited.
Preview or close expired unverified accounts (`PENDING_VERIFICATION`) with
`python manage.py purge_expired_pending_accounts --actor OPERATOR --reason REASON --older-than-hours 72`.
Add `--apply` to close the batch without releasing or replaying consumed invitation redemptions.

The community includes node browsing, topics, replies with floor citations, editing with
revision history (`/topics/<id>/revisions/`), server-side Markdown preview (`/markdown/preview/`),
bookmarks, profiles, V2EX-first responsive templates with CSRF-protected progressive partial
updates (`HX-Request` with full no-JS form fallback), and node operations. Use `python manage.py configure_node --help` to create or
update groups and nodes by their stable slugs with an audit reason.
To rename an existing node, pass its current slug to `configure_node node` and
add `--rename-to NEW_SLUG` alongside the required node settings and audit reason.
Apply migrations first. Previous public node links redirect to the current slug,
and historical slugs stay reserved.
Scoped report review, basic search and topic follows are available. Run
`python manage.py run_notification_worker` to populate inboxes from new reply events.
Run `python manage.py check_outbox --max-due-age 300` to report queue health as JSON.
The output includes separate counters for the mail and notification workers.
Use `--format prometheus` for Prometheus text exposition. Metrics are still
written to stdout when the command exits with an alert.
To publish a snapshot for a local textfile collector, use
`--format prometheus --output-file /collector/bytemoot-outbox.prom`.
Schedule the snapshot every minute and configure node_exporter to read its directory.
Load `deploy/monitoring/outbox.rules.yaml` in Prometheus to alert on failed jobs,
expired leases, overdue jobs, and a snapshot whose modification time stops advancing.
Set the Prometheus target label `bytemoot_outbox: "true"` on node_exporter targets
expected to publish this snapshot to enable the missing-file alert. Monitor scrape
failures separately using the target's `up` metric.
The file is replaced atomically, including when its metrics trigger an alert.
The command exits with an error when it finds failed events, expired worker leases,
or a due event at least 300 seconds old.
After approval and recovery, requeue a failed event by ID with
`python manage.py retry_outbox EVENT_UUID --reason "INCIDENT-ID"`. The action
records the event ID and reason in the change log. Retrying mail can produce a
duplicate if SMTP already accepted the message.
In Compose, apply database migrations first, then start the `notification-worker` service
with the same application image as web.

Search engine indexing defaults to disabled. After SEO review, production can set
`DJANGO_ALLOW_ROBOTS_INDEXING=1` and use `python manage.py set_robots_indexing allow`
with an operator and reason. Both settings are required for public pages to be indexable.
Use `python manage.py set_maintenance on|off --actor OPERATOR --reason REASON`
for planned maintenance. Maintenance returns HTTP 503 for application requests while
leaving health probes and robots.txt available. Registration policy is managed separately.

Behind Nginx, set `DJANGO_TRUSTED_CLIENT_IP_PROXIES` to the dedicated proxy IP or
isolated proxy CIDR so rate limits can use its overwritten `X-Real-IP` header. Keep
this setting empty for direct connections. Do not include client or shared network ranges.

Avatars and post image attachments are validated and re-encoded before they are served.
The development backend stores objects under `private/media`. To preview unreferenced
retired avatar files, run `python manage.py purge_retired_avatars --older-than-days 30`.
Adjust the cutoff to the site's retention policy. Add `--apply` to delete eligible objects
while preserving their database records.
Run `python manage.py check_local_media_write` as the application user on the mounted
media volume to verify write access, hard-link support, and checksum readback.
Use `python manage.py export_media_manifest` to write a versioned media inventory
as NDJSON. Store it with the private backup because it contains object keys and references.
Run `python manage.py verify_media_objects` to check the size and SHA-256 of active file
objects against PostgreSQL. The command is read-only and exits with a failure status
if any object is missing, unreadable or differs from its metadata.

The optional private R2 backend uses
`MEDIA_STORAGE_BACKEND=apps.media.r2.PrivateR2Storage`, `R2_ENDPOINT_URL`, `R2_BUCKET`,
`R2_ACCESS_KEY_ID_FILE` and `R2_SECRET_ACCESS_KEY_FILE`. For Compose, apply
`compose.media.r2.yaml` and place `r2_access_key_id` and `r2_secret_access_key`
in the configured secrets directory. Use a private bucket. Existing
files must be copied and verified before switching backends. Real R2 integration is
pending. Production release is also pending.

Google and GitHub web sign-in are optional. Set `GOOGLE_OAUTH_CLIENT_ID` and
`GOOGLE_OAUTH_CLIENT_SECRET_FILE`, or the corresponding `GITHUB_OAUTH_*` variables.
For Compose deployments, apply `compose.oauth.google.yaml`, `compose.oauth.github.yaml`,
or both. Set the corresponding client IDs and place the secret files
`google_oauth_client_secret` and `github_oauth_client_secret` in the Compose secrets directory
for the providers you enable.
Register the matching callback path `/accounts/google/login/callback/` or
`/accounts/github/login/callback/` on the configured HTTPS site origin.
Run `python manage.py check_oauth_callbacks https://staging.example google github`
with the providers enabled in that deployment to check local configuration and print
the callback URLs to register.
Provider signup flags default to off. Members with a local password can connect a
provider from account settings after verifying that password. Disconnecting also
requires a verified primary email for password login. Real provider callbacks
still require staging verification.
Members who registered through a provider can use their verified primary email
to set their first local password through the password recovery page.

For a local-to-R2 migration, stop media writes for the final copy. Keep the local backend
selected and run `python manage.py copy_media_objects` to verify the source. With the
destination credentials configured, add `--apply` to copy and verify objects in R2.
With Compose, mount the R2 credentials while keeping the copy process on local storage.

```sh
docker compose -f compose.yaml -f compose.prod.yaml -f compose.media.r2.yaml run --rm \
  -e MEDIA_STORAGE_BACKEND=apps.media.storage.PrivateLocalStorage \
  web python manage.py copy_media_objects --apply
```

The command keeps local objects and rejects conflicting destination content. Run
`verify_media_objects` again after switching the application to R2.
To move back to local storage, keep the R2 backend selected and use
`copy_media_objects --to-local` to verify the source. Add `--apply` to copy
into the private media directory, then verify again after switching the backend.
For a separate copy of active media, run
`python manage.py copy_media_objects --backup-directory PATH --apply`.
Pause media writes when pairing this export with a PostgreSQL backup. Keep the
media export with the corresponding database archive for restore testing.
To validate the pair in an isolated container, run
`python scripts/drill_database_restore.py --archive DUMP --image IMAGE --media-directory PATH`.
The media directory is mounted read-only for the size and checksum checks.

## Development

To rehearse a logical PostgreSQL restore with synthetic data, build a local application
image and run `python scripts/drill_database_restore.py --image IMAGE`. The drill
uses a disposable PostgreSQL container with no published ports or persistent volumes.
It measures restore and verification time for the synthetic dataset.
Run `python scripts/drill_pitr.py` to rehearse recovery from a base backup and
archived WAL in a separate disposable container. The drill checks that a write
before the named restore point survives and a later write is excluded.
The application CI workflow runs both drills. Off-site retention and recovery
using staging backups require separate verification.

For a staging instance where the bundled Nginx terminates TLS, apply
`compose.tls.yaml` after `compose.yaml` and `compose.prod.yaml`.
Set `BYTEMOOT_TLS_CERT_FILE` and `BYTEMOOT_TLS_KEY_FILE` to the certificate chain
and private key files. The overlay publishes only HTTPS on `127.0.0.1:8443`
by default. Set the staging host in `DJANGO_ALLOWED_HOSTS` and the full HTTPS
origin, including any non-default port, in `DJANGO_CSRF_TRUSTED_ORIGINS`.

Follow [M1 development instructions](docs/M1-DEVELOPMENT.md) for Docker and host Python
commands, local secrets, tests and migration boundaries. See
[M1 verification evidence](docs/M1-VERIFICATION.md) for executed checks and limitations.

## Design references

- [Development entry point](docs/DEVELOPMENT-START-HERE.md)
- [Architecture](docs/01-TECHNICAL-ARCHITECTURE.md)
- [Canonical data dictionary](schema/data_dictionary.csv): 25 tables / 207 fields
  (24 v1.0.1 canonical tables + ADR-022/ADR-023 additions).
- [Authentication and invitation contracts](docs/03-AUTHENTICATION-AND-INVITES.md)
- [Implementation roadmap](docs/11-IMPLEMENTATION-ROADMAP.md)
- [Full specification](FULL-SPECIFICATION.md)
- [Acceptance test register](quality/TEST-REGISTER.csv): 76 tracked acceptance cases with
  explicit `PASS`, `BLOCKED`, and `NOT_RUN` evidence status.
- [Backup AEAD specification](docs/31-BACKUP-AUTHENTICATED-ENCRYPTION-SPEC.md)
- [RC.4 final acceptance and security report](docs/32-RC4-FINAL-ACCEPTANCE-AND-SECURITY-REPORT.md)
- [Super admin console UX content guidelines](docs/33-CONSOLE-UX-CONTENT-GUIDELINES.md)
- [PostgreSQL append-only role hardening report](docs/34-DB-APPEND-ONLY-ROLE-HARDENING-REPORT.md)
- [Security reporting](SECURITY.md)

Production cutover (`P6`) remains explicitly gated on owner review, live re-verification of
host/third-party checks (`OPS-001`, `OPS-005`, `OPS-006`, `OPS-012`, `STORE-002`), and
fresh production credential rotation.
