#!/usr/bin/env python3
"""Non-destructive repository infrastructure contracts, not runtime tests."""
from pathlib import Path
p = Path(__file__).resolve().parents[1]
needed = [
    "Dockerfile", "compose.yaml", "compose.dev.yaml", "compose.prod.yaml",
    "compose.db-roles.yaml", "compose.pitr.yaml",
    ".env.example", "deploy/env.production.example", "deploy/nginx/bytemoot.conf",
    "deploy/install.sh", "deploy/upgrade.sh", "deploy/backup.sh", "deploy/pg-harden-roles.sh",
    "deploy/scheduled-backup.sh", "deploy/wal-archiver-daemon.py",
    "deploy/systemd/bytemoot-backup.service", "deploy/systemd/bytemoot-backup.timer",
    "deploy/monitoring/backup.rules.yaml", "deploy/monitoring/backup.rules.test.yaml",
    "deploy/restore-drill.sh", "scripts/preflight.sh",
    "scripts/init-local-secrets.sh", "docs/29-DOCKER-DELIVERY-AND-OPERATIONS.md",
    ".github/workflows/release-image.yml",
]
for name in needed:
    assert (p / name).is_file(), f"Missing {name}"
base=(p/"compose.yaml").read_text()
dev=(p/"compose.dev.yaml").read_text()
prod=(p/"compose.prod.yaml").read_text()
assert "/var/lib/postgresql" in base
assert "service_healthy" in base and "db_password" in base
assert "networks: [internal, egress]" in base
assert "127.0.0.1:" in dev and "config.settings.development" in dev
assert "config.settings.production" in prod
assert "BYTEMOOT_RELEASE_READY" in (p/"deploy/install.sh").read_text()
assert "BYTEMOOT_RELEASE_READY" in (p/"deploy/upgrade.sh").read_text()
assert "BLOCKED" in (p/"deploy/backup.sh").read_text()
print("DOCKER STRUCTURE PASS: required files, isolation and release guards present")
