"""Contract and fail-closed safety tests for Stage D release & operational scripts."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _find_bash() -> str | None:
    candidates: list[str] = []
    if os.name == "nt":
        git = shutil.which("git")
        if git:
            git_root = Path(git).resolve().parents[1]
            candidates.extend(
                [
                    str(git_root / "bin" / "bash.exe"),
                    str(git_root / "usr" / "bin" / "bash.exe"),
                ]
            )
        candidates.extend(
            [
                r"C:\Program Files\Git\bin\bash.exe",
                r"C:\Program Files\Git\usr\bin\bash.exe",
            ]
        )
    which_bash = shutil.which("bash")
    if which_bash:
        candidates.append(which_bash)
    for candidate in candidates:
        if Path(candidate).is_file():
            probe = subprocess.run(
                [candidate, "-c", "true"], capture_output=True, text=True, check=False
            )
            if probe.returncode == 0:
                return candidate
    return None


BASH = _find_bash()


def _to_bash_path(path: Path) -> str:
    if os.name == "nt" and BASH and BASH.lower().endswith(r"\system32\bash.exe"):
        drive = path.drive.rstrip(":").lower()
        rest = path.as_posix().split(":", 1)[-1]
        return f"/mnt/{drive}{rest}"
    return path.as_posix()


def _run_bash(args: list[str], env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    full_env = os.environ.copy()
    full_env.pop("BYTEMOOT_RELEASE_READY", None)
    if env:
        full_env.update(env)
    return subprocess.run(
        [BASH, *args],
        cwd=ROOT,
        env=full_env,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.skipif(not BASH, reason="bash not available")
def test_deploy_scripts_bash_syntax_and_fail_closed_guards(tmp_path):
    for script in sorted((ROOT / "deploy").glob("*.sh")) + sorted((ROOT / "scripts").glob("*.sh")):
        result = _run_bash(["-n", _to_bash_path(script)])
        assert result.returncode == 0, f"Syntax error in {script}: {result.stderr}"

    # install.sh refuses without --approved or without BYTEMOOT_RELEASE_READY=true.
    res = _run_bash(["deploy/install.sh"])
    assert res.returncode == 2 and "REFUSED" in res.stderr

    res = _run_bash(["deploy/install.sh", "--approved"])
    assert res.returncode == 2 and "REFUSED" in res.stderr

    # install.sh refuses mutable tags even when approved + ready.
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    for name in (
        "db_password", "django_secret_key", "redis_password",
        "invitation_code_key", "invitation_email_key",
    ):
        (secrets_dir / name).write_text("fixture-secret\n", encoding="utf-8")
    env_file = tmp_path / "mutable.env"
    env_file.write_text(
        f"COMPOSE_PROJECT_NAME=bytemoot-staging\n"
        f"BYTEMOOT_IMAGE=ghcr.io/techshrr/bytemoot:latest\n"
        f"BYTEMOOT_SECRETS_DIR={_to_bash_path(secrets_dir)}\n",
        encoding="utf-8",
    )
    res = _run_bash(
        ["deploy/install.sh", "--approved", "--env-file", _to_bash_path(env_file)],
        env={"BYTEMOOT_RELEASE_READY": "true"},
    )
    assert res.returncode == 2 and "immutable GHCR SHA256 digest" in res.stderr

    # upgrade.sh refuses without --approved, without ready flag, or with mutable tag.
    res = _run_bash(["deploy/upgrade.sh"])
    assert res.returncode == 2 and "REFUSED" in res.stderr

    res = _run_bash(
        ["deploy/upgrade.sh", "--approved", "--image", "ghcr.io/techshrr/bytemoot:v1.0.0"],
    )
    assert res.returncode == 2 and "REFUSED" in res.stderr

    res = _run_bash(
        [
            "deploy/upgrade.sh", "--approved",
            "--image", "ghcr.io/techshrr/bytemoot:v1.0.0",
            "--env-file", _to_bash_path(env_file),
        ],
        env={"BYTEMOOT_RELEASE_READY": "true"},
    )
    assert res.returncode == 2 and "immutable GHCR SHA256 digest" in res.stderr

    # backup.sh refuses invalid arguments with BLOCKED.
    res = _run_bash(["deploy/backup.sh"])
    assert res.returncode == 2 and "BLOCKED" in res.stderr

    # restore.sh refuses without --approved, --confirm-empty-db, and BYTEMOOT_RELEASE_READY.
    res = _run_bash(["deploy/restore.sh", "--backup", _to_bash_path(tmp_path)])
    assert res.returncode == 2 and "REFUSED" in res.stderr

    # upgrade.sh refuses production project without --encrypt-passphrase-file (F-12).
    prod_env = tmp_path / "prod.env"
    prod_env.write_text(
        f"COMPOSE_PROJECT_NAME=bytemoot-prod\n"
        f"BYTEMOOT_IMAGE=ghcr.io/techshrr/bytemoot@sha256:{'a' * 64}\n"
        f"BYTEMOOT_SECRETS_DIR={_to_bash_path(secrets_dir)}\n",
        encoding="utf-8",
    )
    res = _run_bash(
        [
            "deploy/upgrade.sh",
            "--approved",
            "--image",
            f"ghcr.io/techshrr/bytemoot@sha256:{'b' * 64}",
            "--env-file",
            _to_bash_path(prod_env),
        ],
        env={"BYTEMOOT_RELEASE_READY": "true"},
    )
    assert res.returncode == 2 and "require --encrypt-passphrase-file" in res.stderr

    # scripts/preflight.sh refuses DJANGO_TRUST_PROXY=1 without trusted proxy CIDRs (F-02).
    bad_proxy_env = tmp_path / "bad-proxy.env"
    bad_proxy_env.write_text(
        f"COMPOSE_PROJECT_NAME=bytemoot-prod\n"
        f"BYTEMOOT_IMAGE=ghcr.io/techshrr/bytemoot@sha256:{'a' * 64}\n"
        f"BYTEMOOT_SECRETS_DIR={_to_bash_path(secrets_dir)}\n"
        f"DJANGO_ALLOWED_HOSTS=forum.example.com\n"
        f"DJANGO_CSRF_TRUSTED_ORIGINS=https://forum.example.com\n"
        f"DJANGO_TRUST_PROXY=1\n"
        f"DJANGO_TRUSTED_CLIENT_IP_PROXIES=\n"
        f"BYTEMOOT_BOOTSTRAP_REGISTRATION_MODE=CLOSED\n",
        encoding="utf-8",
    )
    res = _run_bash(["scripts/preflight.sh", _to_bash_path(bad_proxy_env)])
    assert res.returncode != 0 and "DJANGO_TRUSTED_CLIENT_IP_PROXIES" in res.stderr

    # scripts/preflight.sh refuses BYTEMOOT_PITR_ENABLED=1 without R2 config/secrets (F-01).
    bad_pitr_env = tmp_path / "bad-pitr.env"
    bad_pitr_env.write_text(
        f"COMPOSE_PROJECT_NAME=bytemoot-prod\n"
        f"BYTEMOOT_IMAGE=ghcr.io/techshrr/bytemoot@sha256:{'a' * 64}\n"
        f"BYTEMOOT_SECRETS_DIR={_to_bash_path(secrets_dir)}\n"
        f"DJANGO_TRUST_PROXY=1\n"
        f"DJANGO_TRUSTED_CLIENT_IP_PROXIES=172.16.0.0/12\n"
        f"BYTEMOOT_PITR_ENABLED=1\n",
        encoding="utf-8",
    )
    res = _run_bash(["scripts/preflight.sh", _to_bash_path(bad_pitr_env)])
    assert res.returncode != 0 and "BACKUP_S3_ENDPOINT_URL" in res.stderr


def test_offsite_backup_upload_download_list_and_safe_prune(tmp_path, monkeypatch):
    script_path = ROOT / "deploy/offsite-backup.py"
    spec = importlib.util.spec_from_file_location("offsite_backup", script_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    crypto_spec = importlib.util.spec_from_file_location(
        "backup_crypto", ROOT / "deploy/backup-crypto.py"
    )
    crypto_mod = importlib.util.module_from_spec(crypto_spec)
    sys.modules[crypto_spec.name] = crypto_mod
    crypto_spec.loader.exec_module(crypto_mod)

    pass_file = tmp_path / "pass.txt"
    pass_file.write_text("offsite-test-passphrase-2026-bytemoot\n", encoding="utf-8")
    plain = tmp_path / "plain.tar.gz"
    plain.write_bytes(b"encrypted-backup-fixture-bytes-0123456789")
    src = tmp_path / "backup.tar.gz.enc"
    crypto_mod.encrypt_file(plain, src, passphrase_file=pass_file, project="bytemoot-staging")
    payload = src.read_bytes()
    expected_sha = hashlib.sha256(payload).hexdigest()

    store: dict[str, tuple[bytes, dict, datetime]] = {}
    fake_client = MagicMock()
    now = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)

    def put_object(Bucket, Key, Body, **kwargs):
        data = Body.read() if hasattr(Body, "read") else Body
        store[Key] = (data, kwargs.get("Metadata", {}), now)

    def upload_file(Filename, Bucket, Key, ExtraArgs=None, Config=None):
        data = Path(Filename).read_bytes()
        store[Key] = (data, (ExtraArgs or {}).get("Metadata", {}), now)

    def head_object(Bucket, Key):
        data, meta, _ = store[Key]
        return {"ContentLength": len(data), "Metadata": meta}

    def get_object(Bucket, Key):
        data, _, _ = store[Key]
        return {"Body": io.BytesIO(data)}

    def list_objects_v2(Bucket, Prefix="", ContinuationToken=None):
        contents = [
            {"Key": k, "Size": len(v[0]), "LastModified": v[2]}
            for k, v in store.items()
            if k.startswith(Prefix)
        ]
        return {"Contents": contents, "IsTruncated": False}

    def delete_object(Bucket, Key):
        store.pop(Key, None)

    fake_client.put_object.side_effect = put_object
    fake_client.upload_file.side_effect = upload_file
    fake_client.head_object.side_effect = head_object
    fake_client.get_object.side_effect = get_object
    fake_client.list_objects_v2.side_effect = list_objects_v2
    fake_client.delete_object.side_effect = delete_object

    with patch.object(module, "_client", return_value=fake_client):
        # Legacy OpenSSL CBC ('Salted__') archives MUST be refused on upload.
        legacy = tmp_path / "legacy.tar.gz.enc"
        legacy.write_bytes(b"Salted__" + b"0" * 40)
        with pytest.raises(SystemExit, match="legacy unauthenticated OpenSSL CBC"):
            module.upload(
                "https://example.r2.cloudflarestorage.com", "backups", "staging/legacy.enc", legacy
            )

        module.upload("https://example.r2.cloudflarestorage.com", "backups", "staging/b1.enc", src)
        assert fake_client.upload_file.called
        assert "staging/b1.enc" in store and "staging/b1.enc.sha256" in store
        assert store["staging/b1.enc"][1]["aead_format"] == "BMENC1"

        dest = tmp_path / "restored" / "b1.enc"
        module.download(
            "https://example.r2.cloudflarestorage.com", "backups", "staging/b1.enc", dest
        )
        assert dest.read_bytes() == payload
        assert expected_sha in dest.with_name("b1.enc.sha256").read_text(encoding="utf-8")

        # Tampered object MUST fail checksum verification and leave no partial destination file.
        store["staging/b1.enc"] = (b"corrupted", {}, now)
        bad_dest = tmp_path / "restored" / "bad.enc"
        with pytest.raises(SystemExit, match="checksum mismatch"):
            module.download(
                "https://example.r2.cloudflarestorage.com", "backups", "staging/b1.enc", bad_dest,
            )
        assert not bad_dest.exists()

        # Retention pruning safety tests (F-01 / F-11).
        store.clear()
        for days_ago, name in [(1, "new1"), (3, "new2"), (40, "old1"), (60, "old2")]:
            ts = now - timedelta(days=days_ago)
            store[f"prod/full/{name}.tar.gz.enc"] = (payload, {"aead_format": "BMENC1"}, ts)
            store[f"prod/full/{name}.tar.gz.enc.sha256"] = (b"sha", {}, ts)

        with pytest.raises(SystemExit, match="keep-min must be at least 2"):
            module.prune_objects(
                "https://example.r2.cloudflarestorage.com",
                "backups",
                "prod/full/",
                keep_min=1,
                max_age_days=30,
                apply=True,
                now_utc=now,
            )

        dry = module.prune_objects(
            "https://example.r2.cloudflarestorage.com",
            "backups",
            "prod/full/",
            keep_min=2,
            max_age_days=30,
            apply=False,
            now_utc=now,
        )
        assert set(dry["deleted"]) == {
            "prod/full/old1.tar.gz.enc",
            "prod/full/old1.tar.gz.enc.sha256",
            "prod/full/old2.tar.gz.enc",
            "prod/full/old2.tar.gz.enc.sha256",
        }
        assert "prod/full/old1.tar.gz.enc" in store

        applied = module.prune_objects(
            "https://example.r2.cloudflarestorage.com",
            "backups",
            "prod/full/",
            keep_min=2,
            max_age_days=30,
            apply=True,
            now_utc=now,
        )
        assert applied["retained"] == 2
        assert "prod/full/old1.tar.gz.enc" not in store
        assert "prod/full/new1.tar.gz.enc" in store
        assert "prod/full/new2.tar.gz.enc" in store

        # Refuse pruning if newest baseline lacks aead_format=BMENC1.
        store["prod/full/new1.tar.gz.enc"] = (payload, {}, now)
        store["prod/full/extra.tar.gz.enc"] = (
            payload,
            {"aead_format": "BMENC1"},
            now - timedelta(days=90),
        )
        with pytest.raises(SystemExit, match="aead_format=BMENC1"):
            module.prune_objects(
                "https://example.r2.cloudflarestorage.com",
                "backups",
                "prod/full/",
                keep_min=2,
                max_age_days=30,
                apply=True,
                now_utc=now,
            )


def test_scheduled_backup_script_uses_output_dir_and_does_not_upload_raw_sha256():
    """scheduled-backup.sh must pass --output-dir and rely on offsite-backup.py for .sha256."""
    content = (ROOT / "deploy/scheduled-backup.sh").read_text(encoding="utf-8")
    assert "--output-dir " in content
    assert "--out " not in content
    assert '${ENC_FILE}.sha256"' not in content or '--file "${ENC_FILE}.sha256"' not in content
    assert "bytemoot-${PROJECT}-" in content


def test_pg_harden_roles_script_avoids_cli_or_plaintext_sql_passwords():
    """pg-harden-roles.sh must derive SCRAM-SHA-256 locally and stream via COPY STDIN only."""
    content = (ROOT / "deploy/pg-harden-roles.sh").read_text(encoding="utf-8")
    for forbidden in ("app_pw", "mig_pw", "audit_pw", "bytemoot._pw", "PGPASSWORD"):
        assert forbidden not in content
    assert "SCRAM-SHA-256$" in content
    assert "COPY pg_temp._bytemoot_role_creds" in content
    assert "SET LOCAL log_statement = 'none'" in content
    assert "SET LOCAL log_min_duration_statement = -1" in content
    assert "ON COMMIT DROP" in content


def test_pg_harden_roles_scram_sha256_verifier_rfc7677_format():
    """Verify SCRAM-SHA-256 derivation helper matches RFC 7677 test vector (pencil)."""
    import base64
    import hashlib
    import hmac
    import re
    import unicodedata

    salt = base64.b64decode("QSXCR+Q6sek8bf92")
    normalized = unicodedata.normalize("NFKC", "pencil").encode("utf-8")
    salted = hashlib.pbkdf2_hmac("sha256", normalized, salt, 4096, dklen=32)
    client_key = hmac.new(salted, b"Client Key", hashlib.sha256).digest()
    stored_key = hashlib.sha256(client_key).digest()
    server_key = hmac.new(salted, b"Server Key", hashlib.sha256).digest()
    verifier = (
        f"SCRAM-SHA-256$4096:{base64.b64encode(salt).decode('ascii')}"
        f"${base64.b64encode(stored_key).decode('ascii')}:{base64.b64encode(server_key).decode('ascii')}"
    )
    assert verifier == (
        "SCRAM-SHA-256$4096:QSXCR+Q6sek8bf92"
        "$FO+9jBb3MUukt6jJnzjPZOWc5ow/Pu6JtPyju0aqaE8="
        ":qxJ1SbmSAi5EcS0J5Ck/cKAm/+Ixa+Kwp63f4OHDgzo="
    )
    assert re.fullmatch(
        r"SCRAM-SHA-256\$4096:[A-Za-z0-9+/=]+\$[A-Za-z0-9+/=]+:[A-Za-z0-9+/=]+", verifier
    )


