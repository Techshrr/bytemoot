#!/usr/bin/env bash
set -Eeuo pipefail
cd "$(dirname "$0")/.."
umask 077
mkdir -p deploy/secrets
[[ -f .env ]] || cp .env.example .env
python3 - <<'PY'
from pathlib import Path
import secrets
root=Path('deploy/secrets')
for filename in ['db_password', 'django_secret_key', 'redis_password',
                 'invitation_code_key', 'invitation_email_key']:
    token = secrets.token_urlsafe(64)
    p=root/filename
    if not p.exists():
        with p.open('x') as f: f.write(token+'\n')
        p.chmod(0o600)
        print('Generated',p)
    else:
        print('Preserved',p)
PY
echo 'Local credentials only: never commit .env or deploy/secrets.'
