# ByteMoot — Start here before implementation

The 28 topic documents under `docs/` and the schema dictionary are the **v1.0.1 FINAL** design baseline, not proof of runtime completion.

1. Read `../AGENTS.md`, `../README.md`, `01-TECHNICAL-ARCHITECTURE.md`, `02-DATABASE-ERD-AND-FIELDS.md`, `03-AUTHENTICATION-AND-INVITES.md`.
2. Use `11-IMPLEMENTATION-ROADMAP.md` with `14-DJANGO-MODELS-IMPLEMENTATION.md`, `15-MIGRATIONS-PLAN.md`, `16-AUTH-INTEGRATION-IMPLEMENTATION.md`, `17-ENVIRONMENT-IMPLEMENTATION.md`.
3. Enforce registration invariants from `03`, `16`, `22`; execute required P0 checks from `09` and `25`.
4. First establish staging, custom User model, real database migrations and tests; then full signup/login with email, Google, GitHub and invite gating; then nodes, topics, replies, moderation and ancillary modules.
5. Keep migration/code/tests/docs together in each PR. No production release without owner authorization and real evidence of staging, security, OAuth, browsers and restore drill.
6. When spec needs revision, create an ADR. Retain backward compatibility and source data ownership.

The original final ZIP is a separate owner-held archive. This repository uses the same 28 topic specifications; machine-readable quality registers begin as planning data and no test is marked PASS until actually run.
