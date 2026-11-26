# M1 development foundation

Official repository: https://github.com/Techshrr/bytemoot

M1 implements the Django project, custom user initial migration, isolated settings,
minimal SSR page, liveness/readiness endpoints and application CI definition.
M1 itself did not implement registration. Current internal registration and invitation services
are described in [M2a notes](M2-CORE.md); public flows remain unavailable.
The original v1.0.1 documents describe the target system, not delivered functionality.

## Local Docker workflow

Install Docker Engine/Desktop with Compose. From the repository root:

```sh
bash scripts/init-local-secrets.sh
docker compose -f compose.yaml -f compose.dev.yaml up -d postgres redis
docker compose -f compose.yaml -f compose.dev.yaml build web
docker compose -f compose.yaml -f compose.dev.yaml run --rm web python manage.py migrate --noinput
docker compose -f compose.yaml -f compose.dev.yaml up -d web
docker compose -f compose.yaml -f compose.dev.yaml exec web pytest
```

Open http://127.0.0.1:8000/. `/healthz` checks the process;
`/readyz` checks database migration readiness and authenticated Redis connectivity.
Failure responses contain no connection details. No admin/signup routes are exposed.
Secrets are generated once under ignored `deploy/secrets/`; rerunning initialization
preserves them. Do not rotate the database password file without also updating the database.

Only the development overlay adds a non-internal network for database/cache localhost
port publishing. PostgreSQL remains on 54328 and Redis on 6379 by default; override
`BYTEMOOT_DEV_DB_PORT` and `BYTEMOOT_DEV_REDIS_PORT` if occupied. Production does not
publish these ports. Redis uses its own password secret and protected mode.

Stop services with `docker compose -f compose.yaml -f compose.dev.yaml stop`.
Do not use `down -v` on data you want to retain.

## Host Python workflow (PowerShell)

Python 3.13 is the project baseline. Existing Python 3.14 installations need not be removed.
Django 5.2.8+ supports Python 3.14, but this project's lock/runtime range stays at 3.13
until the whole dependency set is tested under a separately reviewed baseline change.

```powershell
uv sync --locked
$env:DB_PASSWORD_FILE = "$PWD/deploy/secrets/db_password"
$env:DJANGO_SECRET_KEY_FILE = "$PWD/deploy/secrets/django_secret_key"
$env:REDIS_PASSWORD_FILE = "$PWD/deploy/secrets/redis_password"
uv run python manage.py migrate
uv run pytest --basetemp=private/pytest
uv run ruff check .
uv run python manage.py makemigrations --check --dry-run
uv run python manage.py runserver 127.0.0.1:8000
```

On the initial Windows workspace, uv is installed at `private/tools/bin/uv.exe`
and Python 3.13 at `private/python`; `.venv/Scripts/python.exe` can run management
commands directly. These machine-local paths are not committed or copied into images.

## Model and migration contract

`accounts.User` derives from AbstractUser and is created in `accounts/0001_initial`.
The migration retains inherited permission/group relations. Database checks enforce
valid status/origin, lowercase ASCII username format, nonempty email and ACTIVE iff
is_active. Email uniqueness uses lower(email); input normalization follows the baseline's
NFC/casefold/IDNA rule. Internal ORM writes do not replace service validation.
RegistrationService normalizes ordinary email registration before writing.

Ordinary manager account creation remains blocked; use RegistrationService internally. Local `createsuperuser` is the
explicit administrator bootstrap path, not an ordinary registration endpoint. No user
admin is registered. Pending users default to inactive; lifecycle services arrive in M2.

This first migration targets a new database. It adds a user table, inherited M2M tables,
checks and indexes; no legacy rows are transformed. Reversing it removes user data and
is suitable only for disposable development databases. Preserve data and use forward
corrective migrations once a deployment has users. Never use `--fake` to conceal drift.

## Delivery boundaries

The GitHub workflow definition is not evidence of a successful remote CI run.
Production install/upgrade/release guards remain blocked. OAuth staging validation,
backup/restore, load tests and full browser acceptance
belong to later milestones. No production service or real credentials are used by M1.
