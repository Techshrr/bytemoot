# Upgrade notes

Official repository: https://github.com/Techshrr/bytemoot

## M1 to M2a (development only)

Preserve existing volumes and secrets. Run `bash scripts/init-local-secrets.sh` to add
independent `invitation_code_key` and `invitation_email_key` files without replacing
existing credentials. Rebuild web, run `python manage.py migrate --noinput` with the new
image, then recreate web as described in [M2a notes](docs/M2-CORE.md).
This adds allauth account tables, five application tables and a CLOSED policy seed.
Existing accounts migration history is unchanged. The seed preserves any existing policy.
Keep the added tables on application rollback; do not reverse schema migrations on populated
data. The seed reverse operation intentionally preserves policy. Production upgrade is not approved.

M1 adds executable source to the design-only baseline. There is no prior released
application schema to upgrade. Use a new development database and follow
[the M1 runbook](docs/M1-DEVELOPMENT.md). Preserve local secret files and existing volumes.
Redis now requires `deploy/secrets/redis_password`; rerun local secret initialization
to generate only missing secrets, then recreate development services.

Do not run production install/upgrade scripts: their release gates remain blocked.
Reversing the initial accounts migration deletes user data; use only disposable test
databases for reverse-migration experiments. Back up any data before future upgrades.
