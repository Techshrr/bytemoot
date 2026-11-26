# M2a registration transaction core

Official repository: https://github.com/Techshrr/bytemoot

## Scope

Internal services implement the database registration policy, invitation issue/revoke,
advisory precheck and atomic redemption. Email registration creates an inactive
PENDING_VERIFICATION user, an allauth primary unverified EmailAddress, any required
redemption/counter increment and account.registered.v1 outbox record in one transaction.
The policy row is locked before the invitation. Missing policy denies registration.

OPEN ignores invitation codes. INVITE_ONLY requires and consumes a valid code. CLOSED
blocks ordinary account creation. This follows specification 03 section 4.2 and the owner's
2026-10-29 clarification. Policy changes increment version and record an audit entry.
Only active superusers may use internal issue/revoke/policy services; authority is read
from the database rather than trusted from a stale caller object.

There are no public registration/admin routes. allauth's default save adapter and the
ordinary User manager reject creation; social registration explicitly rejects calls.
Direct ORM access remains privileged internal code, not a public authorization boundary.
No login, verification emails, provider callbacks or outbox worker is delivered here.
Reauthentication, rate limits and neutral public error mapping are required before HTTP exposure.

## Secrets and local execution

Run `bash scripts/init-local-secrets.sh` to generate only missing secret files, including
independent invitation_code_key and invitation_email_key. Compose mounts these through
INVITATION_CODE_KEY_FILE and INVITATION_EMAIL_KEY_FILE. Never print or commit their contents.
Host execution can set the same variables to absolute local paths.

Invitations contain 256 random bits and a version prefix. Only HMAC-SHA256 digests are stored;
bound email digests use a separate key and the same normalization as accounts. Audit/outbox
payloads contain IDs/state, not tokens or email addresses. Operator notes/reasons are stored;
do not put credentials or unnecessary personal information in them.

The environment-file configuration supplies version 1. Rotation requires a reviewed settings
change to INVITATION_CURRENT_KEY_VERSION, INVITATION_CODE_KEYS and INVITATION_EMAIL_KEYS.
Retain matching old code/email keys while old invitations remain valid. No rotation UI is present.

```sh
bash scripts/init-local-secrets.sh
docker compose -f compose.yaml -f compose.dev.yaml up -d postgres redis
docker compose -f compose.yaml -f compose.dev.yaml build web
docker compose -f compose.yaml -f compose.dev.yaml run --rm web python manage.py migrate --noinput
docker compose -f compose.yaml -f compose.dev.yaml up -d web
docker compose -f compose.yaml -f compose.dev.yaml exec web pytest -q
```

Run only one pytest process against a given test database. The development PostgreSQL
configuration allows 150 connections for the 100-thread test; CI configures the same limit.
Tests use synthetic example.com addresses and test-only keys. They create/drop a test database.

## Migration impact and rollback

New tables: siteconfig_registration_policy, siteconfig_change_log, invitations_invitation,
invitations_redemption, notifications_outbox_event, plus locked allauth account migrations.
Foreign keys protect invitation issuers/redemptions; audit actors use SET_NULL. PostgreSQL
checks enforce modes, states, quota bounds and nonnegative attempts; unique indexes enforce
redemption per user, token digest and outbox idempotency. These are new tables, without
backfills on existing application rows. Existing accounts.0001 is unchanged.

siteconfig.0002 uses historical models to seed CLOSED only when missing. Its reverse is
deliberately a no-op, preserving operator policy. Reversing initial schema migrations deletes
data and is suitable only for disposable databases. Keep added tables on application rollback;
preserve backups and secrets. Staging upgrade/restore rehearsals remain outstanding.

## Verification — 2026-11-06

Windows Python 3.13.17, Django 5.2.18, allauth 65.21.0, PostgreSQL 18 development services:

- PASS: `.venv/Scripts/python.exe -m pytest -q` — final run 98 passed in 8.26s.
  DB_PASSWORD_FILE and REDIS_PASSWORD_FILE pointed to local ignored secret files.
- PASS: `python manage.py makemigrations --check --dry-run --settings=config.settings.test`
  — no changes detected; `ruff check .` passed.
- PASS: development Docker image build and both development/production Compose config validation.
- PASS: `python scripts/check_docker_structure.py`.
- PASS: container `pytest -q` — 98 passed in 51.81s; container Django check and
  migration drift check passed. All 13 new migrations applied to the existing development
  database; policy verified CLOSED. `/healthz` and `/readyz` both returned status ok.
- PASS: `python scripts/check_spec.py`, shell syntax checks and `git diff --check`.
- PASS: local secret-value scan of 133 nonignored paths found no matches. This is a limited
  exact-value check, not a comprehensive secret or security audit.

The full suite includes one winner and 99 exhausted responses under 100 simultaneous
connections, policy-close/invite-only changes while registration waits on the policy lock,
expired/revoked/bound invitation denial, duplicate identities, rollback on outbox/audit failure,
key rotation and actual database constraint rejection. Initial full run found the unfinished
unknown-key-version case (97 passed, 1 failed); it now returns INVITE_INVALID and the suite passed.
The first container run exposed a test parameter named `keys` shadowing the autouse fixture:
the shared-key case used the environment email key instead of its test key. Renaming the fixture
restored the intended assertion; the final container suite above passed.

allauth integration review covered installed account/forms.py BaseSignupForm.save,
account/adapter.py new_user/save_user and account/models.py EmailAddress. The default form
calls the disabled save adapter before email setup. This is a scoped source review, not a full
dependency security audit. Socialaccount providers are not installed or routed.

NOT_RUN: remote GitHub CI, staging deployment, real OAuth, SMTP delivery, production deployment,
full security audit and backup/restore drill. Browser flows are unchanged; no new UI acceptance
is claimed. M1's browser evidence remains historical.
