# Changelog

Official repository: https://github.com/Techshrr/bytemoot

## Unreleased

- Add `purge_expired_pending_accounts` service and audited management command to close expired
  `PENDING_VERIFICATION` accounts without releasing or replaying consumed invitations (`AUTH-030`).
- Add unified V2EX-first SSR base layout (`base.html`), semantic light/dark design tokens,
  reply-to floor citations, author/moderator revision history views, server-side Markdown preview,
  and CSP-safe progressive partial updates (`HX-Request`, CSRF, `private, no-store`, full no-JS
  fallback) with automated tests (`UI-011`, `UI-012`, `UI-013`).
- Implement full M2 web auth/OAuth/recovery/closure/export/suspension, M3 community/moderation/
  search/media/notifications, and M4 outbox monitoring, Compose overlays, and restore/PITR drills.
- Add internal registration policy and invitation services with audit records and CLOSED seed.
- Create pending users, primary unverified email addresses, invitation redemptions and outbox
  records atomically; keep public signup and social account creation disabled.
- Add database constraint, rollback and 100-request contention tests. OPEN never consumes invites.

- Add the Django M1 application foundation, initial custom-user migration, isolated settings,
  minimal SSR page and dependency readiness endpoint.
- Add locked dependencies, application tests and a CI workflow definition.
- Enable authenticated Redis and development-only localhost database/cache access.

The v1.0.1 number identifies the imported design baseline, not an application release.
See RELEASE-CHANGELOG.md for that baseline's history and docs/M1-VERIFICATION.md for
actual verification. No production release has been performed.
