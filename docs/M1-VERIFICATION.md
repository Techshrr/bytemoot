# M1 verification — 2026-10-25

Official repository: https://github.com/Techshrr/bytemoot

Scope: local working-tree implementation on imported base `e8c1bab`; not a release,
remote CI result, full security audit or staging/production deployment.

| Check | Result | Evidence |
|---|---|---|
| Python/dependencies | PASS | Python 3.13.17, Django 5.2.18; uv 0.13.5 `sync --locked` |
| Development image | PASS | `docker compose -f compose.yaml -f compose.dev.yaml build web` |
| PostgreSQL migrations | PASS | `python manage.py migrate --noinput --settings=config.settings.test`; all 16 migrations applied including accounts.0001_initial |
| Host tests | PASS | `python -m pytest --basetemp=private/pytest-final -q`: 25 passed |
| Linux container tests | PASS | `docker compose -f compose.yaml -f compose.dev.yaml exec -T web pytest -q --basetemp=/tmp/bytemoot-pytest`: 25 passed |
| Migration drift | PASS | `python manage.py makemigrations --check --dry-run`: No changes detected |
| Ruff | PASS | `ruff check .`: All checks passed |
| Specification / Docker structure | PASS | Existing check_spec.py and check_docker_structure.py both passed |
| Local secret leakage check | PASS (limited) | Compared all 101 non-ignored source/doc files against the three generated local secret values: zero matches. This is not a general secret-history audit. |
| Django deployment checks | PASS with warning | `check --deploy --settings=config.settings.production`: only security.W021 (HSTS preload deliberately not enabled for an unapproved domain) |
| Compose dev/prod resolution | PASS | Both overlays `config --quiet` exited 0 |
| Actual HTTP | PASS | localhost:8000 `/healthz` and `/readyz` returned 200 with status ok |
| Browser smoke | PASS with limitation | Playwright opened ByteMoot homepage and captured 390×844 and 1440×900 views. One console 404 for absent favicon; no application JavaScript exists. This is not full community UI acceptance. |
| Remote GitHub CI | NOT_RUN | Workflow added locally; no push performed |
| OAuth, invitations, concurrency | NOT_RUN | M2 functionality absent |
| Staging, restore, production | NOT_RUN | Outside M1; release gates remain blocked |

Host integration checks used local ignored secret files, not production credentials.
Pytest created its separate test database. The 76-case design register remains unchanged;
M1 tests do not establish those later acceptance cases as passed.

## Problems found and resolved

- Internal-only Docker networks did not publish usable localhost database/cache ports.
  Development overlay now adds a bridge network; production network isolation is unchanged.
- Redis protected mode rejected app connections without authentication. Added separate
  secret-file password and client password configuration; protected mode stays enabled.
- Dependency connectivity alone marked an unmigrated database ready. Readiness now
  checks the pending migration plan; a regression was observed failing before the fix.
- Docker Hub token transport failed twice. Direct official Python image pull succeeded,
  and the subsequent build completed. No registry mirror or TLS bypass was introduced.

## Boundaries and rollback

Only accounts.User is implemented from the canonical business dictionary. Remaining
domain models and RegistrationService are deferred to M2/M3. Administrator bootstrap
is local only; ordinary manager registration and public signup/admin routes are blocked.
No production configuration was activated. Stop local containers without deleting volumes;
do not reverse the accounts migration against data to retain. See M1-DEVELOPMENT.md.
