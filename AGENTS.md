# ByteMoot — Mandatory Agent / Developer Instructions

**Design baseline:** ByteMoot v1.0.1 FINAL (2026-10-16). This repository initially contains design and implementation specifications, **not** a completed Django system. Never claim an implementation, migration, security audit, browser test or deployment passed unless actually executed.

## Required reading and precedence
1. Read `README.md`, this file, and `docs/DEVELOPMENT-START-HERE.md` before changing anything.
2. Consult the relevant `docs/NN-*.md` and `schema/data_dictionary.csv`. For auth consult 03, 16 and 22; for database consult 02, 14 and 15; for releases consult 09, 25 and 27.
3. Priority: S0 security invariants > authentication/invitation contracts > canonical data model > approved ADRs > specific implementation standards > general README. Do not silently resolve conflicts; propose a documented ADR.
4. Inspect existing code and tests before editing. Preserve current architecture, normal features, brand assets and behavior; keep changes narrowly scoped.

## Architecture and quality
- Python 3.13, Django 5.2 LTS, PostgreSQL 18, Modular Monolith (one Django app deployment and primary database, clean bounded Django apps).
- Django Templates SSR; minimal native JS; HTMX only when it meaningfully simplifies local interactions. V2EX is first *conceptual* layout reference, NodeSeek second; do not copy code, assets, branding or trademarks.
- Nginx + Gunicorn WSGI, Docker Compose. Redis for caches/rate limits, never durable truth. PostgreSQL Transactional Outbox + Worker for reliable background work. SearchProvider and StoragePort must remain replaceable.
- Module writes via owned services; do not mutate another domain's private tables casually. PostgreSQL constraints and transactional writes are the source of truth.
- Custom `AUTH_USER_MODEL` must be defined before the first migration. Never edit existing released migration history without a safe upgrade plan.
- Avoid speculative frameworks, microservices, Kubernetes, extra runtimes, excessive dependencies or a rearchitecture without measurable need and approved ADR.

## S0 registration policy — must hold on all paths
- Three server-enforced modes: `OPEN`, `INVITE_ONLY`, `CLOSED`; default to CLOSED until explicitly configured.
- All **new account creation** (email/password, Google OIDC, GitHub OAuth, OAuth auto-signup, future endpoints) MUST go through one `RegistrationService` final transaction authorization gate.
- INVITE_ONLY requires a valid invite consumed atomically within the same transaction as account creation and identity/outbox records; CLOSED blocks new ordinary registrations. Lock the active policy and invite against concurrency. Test 100-way same-code contention and policy toggles during callback.
- Existing users may log in in any registration mode; a signed-in, recently re-authenticated user may link a provider without a signup invite. Never auto-merge by matching email. Provider identities are keyed by provider and stable subject; validate state, redirect, replay, expiry and trust.
- Client-side validation or django-allauth adapters cannot be the only control. Run security regression tests after any auth dependency/adapter updates.

## Security and operations
- Server-side object authorization on every read/write, safe rendering/uploads, CSRF/XSS defense, rate limits, audit trail, privacy/retention, secure sessions, proxy trust and CSP.
- No secrets, real credentials, production data or sensitive logs in git, fixtures, screenshots or prompts.
- Before every schema alteration consider foreign keys, indexes, locking, default values, reverse migration, high-volume rollout and recovery.
- Do not deploy production, change real credentials, run destructive commands or modify irrecoverable live data without the repository owner's explicit approval.
- Perform staging checks and focused + affected regression tests; verify mobile/desktop and browser console where tools permit.
- For each PR document scope, spec/ADR, migration impact, exact commands and PASS/FAIL/BLOCKED/NOT_RUN evidence, privacy/security, screenshots when relevant and rollback plan. Planned tests are not PASS.

## AI tool compatibility
- Codex: this root AGENTS.md is binding.
- Claude: CLAUDE.md points here.
- GitHub Copilot: .github/copilot-instructions.md points here.
- If instructions and current code conflict, preserve safety, report the mismatch and obtain review rather than quietly weakening rules.
