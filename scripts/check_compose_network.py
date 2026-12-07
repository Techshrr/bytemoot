"""Check the resolved production Compose network model supplied on stdin."""

import argparse
import json
import sys
from ipaddress import ip_address


def check_secret_file(services, consumer, variable):
    secret_name = variable.lower()
    environment = services[consumer]["environment"]
    assert environment[f"{variable}_FILE"] == f"/run/secrets/{secret_name}"
    assert not environment.get(variable)
    assert {
        name for name, service in services.items()
        if any(secret["source"] == secret_name for secret in service.get("secrets", []))
    } == {consumer}


def check(config, *, tls=False, mail=False, r2=False, oauth=False, pitr=False, db_roles=False):
    services = config["services"]
    assert config["networks"]["internal"]["internal"] is True
    for name in ("postgres", "redis"):
        assert set(services[name]["networks"]) == {"internal"}, name
    for name, service in services.items():
        assert service.get("network_mode") != "host", name
        if name != "nginx":
            assert not service.get("ports"), f"{name} publishes a host port"
    for name in ("nginx", "web"):
        assert "internal" in services[name]["networks"], name
    assert {name for name, service in services.items() if "ingress" in service["networks"]} == {
        "nginx"
    }
    ports = services["nginx"]["ports"]
    media_mounts = [
        (name, mount["target"])
        for name, service in services.items()
        for mount in service.get("volumes", [])
        if mount.get("source") == "private_media"
    ]
    assert media_mounts == [("web", "/app/private/media")], "Private media belongs to Web only"
    expected_port = 8443 if tls else 8080
    assert len(ports) == 1 and ports[0]["target"] == expected_port
    assert ip_address(ports[0]["host_ip"]).is_loopback, "Default nginx bind must be loopback"
    if tls:
        assert services["web"]["environment"]["DJANGO_TRUST_PROXY"] == "1"
        assert {secret["source"] for secret in services["nginx"]["secrets"]} == {
            "nginx_tls_certificate", "nginx_tls_key",
        }
    if mail:
        worker = services["mail-worker"]
        assert set(worker["networks"]) == {"internal", "egress"}
        check_secret_file(services, "mail-worker", "SMTP_PASSWORD")
        assert all(
            worker["environment"].get(variable)
            for variable in ("SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_FROM_EMAIL")
        )
    if r2:
        web = services["web"]
        assert set(web["networks"]) == {"internal", "egress"}
        environment = web["environment"]
        assert environment["MEDIA_STORAGE_BACKEND"] == "apps.media.r2.PrivateR2Storage"
        assert environment["R2_ENDPOINT_URL"].startswith("https://")
        assert environment["R2_BUCKET"]
        for variable in ("R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY"):
            check_secret_file(services, "web", variable)
    if oauth:
        web = services["web"]
        assert set(web["networks"]) == {"internal", "egress"}
        for provider in ("GOOGLE", "GITHUB"):
            assert web["environment"][f"{provider}_OAUTH_CLIENT_ID"]
            check_secret_file(services, "web", f"{provider}_OAUTH_CLIENT_SECRET")
    if pitr:
        archiver = services["wal-archiver"]
        assert set(archiver["networks"]) == {"internal", "egress"}
        assert archiver.get("user") not in (None, "0", "0:0", "root")
        assert archiver["environment"]["BACKUP_S3_ENDPOINT_URL"].startswith("https://")
        assert archiver["environment"]["BACKUP_S3_BUCKET"]
        assert "no-new-privileges:true" in archiver.get("security_opt", [])
        check_secret_file(services, "wal-archiver", "BACKUP_S3_ACCESS_KEY_ID")
        check_secret_file(services, "wal-archiver", "BACKUP_S3_SECRET_ACCESS_KEY")
        assert archiver["environment"]["BYTEMOOT_BACKUP_PASSPHRASE_FILE"] == (
            "/run/secrets/backup_passphrase"
        )
        pg_cmd = " ".join(services["postgres"].get("command", []))
        assert "archive_mode=on" in pg_cmd and "archive_timeout=180" in pg_cmd
    if db_roles:
        assert {
            name for name, service in services.items()
            if any(secret["source"] == "db_password" for secret in service.get("secrets", []))
        } == {"postgres"}, "Only postgres may mount superuser db_password secret"
        for runtime_svc in ("web", "notification-worker", "mail-worker"):
            if runtime_svc in services:
                svc = services[runtime_svc]
                assert svc["environment"]["DB_USER"] == "bytemoot_app", runtime_svc
                assert svc["environment"]["DB_PASSWORD_FILE"] == "/run/secrets/db_app_password"
                assert any(s["source"] == "db_app_password" for s in svc.get("secrets", []))
        assert "migrator" in services, "Hardened db-roles overlay must define migrator"
        mig = services["migrator"]
        assert set(mig["networks"]) == {"internal"}
        assert mig["environment"]["DB_USER"] == "bytemoot_migrator"
        assert mig["environment"]["DB_PASSWORD_FILE"] == "/run/secrets/db_migrator_password"
        assert {
            name for name, service in services.items()
            if any(s["source"] == "db_migrator_password" for s in service.get("secrets", []))
        } == {"migrator"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tls", action="store_true", help="Check the TLS overlay.")
    parser.add_argument("--mail", action="store_true", help="Check the mail worker overlay.")
    parser.add_argument("--r2", action="store_true", help="Check the private R2 overlay.")
    parser.add_argument("--oauth", action="store_true", help="Check both OAuth overlays.")
    parser.add_argument("--pitr", action="store_true", help="Check the PITR WAL archiver overlay.")
    parser.add_argument(
        "--db-roles", action="store_true", help="Check 4-role PostgreSQL isolation."
    )
    args = parser.parse_args()
    check(
        json.load(sys.stdin),
        tls=args.tls,
        mail=args.mail,
        r2=args.r2,
        oauth=args.oauth,
        pitr=args.pitr,
        db_roles=args.db_roles,
    )
    print("Production Compose network checks passed.")
