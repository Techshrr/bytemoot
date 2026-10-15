# Final baseline import provenance

- **Repository**: Techshrr/bytemoot, `main`
- **Source specification**: ByteMoot v1.0.1 FINAL, 2026-10-16.
- **Canonical prose**: the original 28 topic specifications are imported from the owner's full FINAL compilation; `FULL-SPECIFICATION.md` contains that compilation.
- **Schema source of truth**: `schema/data_dictionary.csv` and `docs/02-DATABASE-ERD-AND-FIELDS.md` (24 logical business tables, 204 defined logical fields).
- **AI contract**: `AGENTS.md`, `CLAUDE.md`, `.github/copilot-instructions.md` and the root README define an on-repository reading path; the 28 topic documents are normative.
- **Repository-maintained derivatives**: `quality/TEST-REGISTER.csv`, `quality/MAINTENANCE-CALENDAR.csv`, `RELEASE-MANIFEST.json`, and `schema/generate_schema.py` have been recreated/adapted for the Git repository rather than claimed to be byte-identical to the archived ZIP. Their initial status is planning-only.
- **Archived checksum note**: Offline ZIP checksum entries cannot be assumed to cover newly added Git-only files. Git commit identity and the CI `spec-check` cover repository provenance and structural checks.
- **Release status**: No Django application code, database migration run, OAuth staging validation, browser E2E, deployment or restore drill has been completed by this documentation import.
- **Change control**: Modify baseline decisions through ADR and reviewed PRs; preserve security invariants and record testing evidence.

See `docs/23-FIVE-YEAR-LIFECYCLE-AND-UPGRADES.md` and `docs/27-CHANGE-CONTROL-AND-ADR-REVIEW.md`.
