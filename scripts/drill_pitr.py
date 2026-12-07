"""Recover an isolated PostgreSQL cluster to a named WAL restore point."""

import time
from subprocess import CalledProcessError

from drill_database_restore import docker

IMAGE = "postgres:18.6-bookworm"


def drill():
    container = docker(
        "run", "-d", "--rm", "--network", "none", "--tmpfs", "/var/lib/postgresql",
        "-e", "POSTGRES_HOST_AUTH_METHOD=trust", IMAGE,
        "-c", "archive_mode=on",
        "-c", "archive_command=mkdir -p /tmp/wal && cp %p /tmp/wal/%f.tmp "
        "&& mv /tmp/wal/%f.tmp /tmp/wal/%f",
        capture=True,
    ).strip()
    try:
        def run(*args):
            return docker("exec", "-u", "postgres", container, *args, capture=True).strip()

        def sql(statement, port="5432"):
            return run(
                "psql", "-h", "127.0.0.1", "-p", port, "-U", "postgres",
                "-At", "-v", "ON_ERROR_STOP=1", "-c", statement,
            )

        run("sh", "-ec", "for i in $(seq 1 45); do "
            "pg_isready -h 127.0.0.1 && exit 0; sleep 1; done; exit 1")
        sql(
            "CREATE ROLE bytemoot_audit_maintenance "
            "NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT; "
            "CREATE ROLE drill_audit_op LOGIN NOSUPERUSER; "
            "GRANT bytemoot_audit_maintenance TO drill_audit_op; "
            "CREATE TABLE drill (id integer PRIMARY KEY, "
            "written_at timestamptz NOT NULL DEFAULT clock_timestamp()); "
            "INSERT INTO drill (id) VALUES (1)"
        )
        run("pg_basebackup", "-h", "127.0.0.1", "-D", "/tmp/recovery", "-X", "stream")
        unexpected = "/tmp/recovery/unexpected-drill-file"
        run("touch", unexpected)
        try:
            run("pg_verifybackup", "/tmp/recovery")
        except CalledProcessError as exc:
            if "unexpected-drill-file" not in exc.stderr:
                raise
        else:
            raise RuntimeError("Backup verification accepted a file absent from the manifest.")
        finally:
            run("unlink", unexpected)
        print(run("pg_verifybackup", "/tmp/recovery"))
        sql("INSERT INTO drill (id) VALUES (2)")
        segment = sql("SELECT pg_walfile_name(pg_create_restore_point('bytemoot_drill'))")
        sql("INSERT INTO drill (id) VALUES (3)")
        archive_started = time.monotonic()
        sql("SELECT pg_switch_wal()")
        run("sh", "-ec", 'for i in $(seq 1 45); do '
            'test -s "/tmp/wal/$1" && exit 0; sleep 1; done; exit 1', "wait", segment)
        print(f"Restore-point WAL archived in {time.monotonic() - archive_started:.2f}s.")
        started = time.monotonic()
        run("touch", "/tmp/recovery/recovery.signal")
        run(
            "pg_ctl", "-D", "/tmp/recovery", "-l", "/tmp/recovery.log", "-w", "-t", "45",
            "-o", "-p 5433 -c archive_mode=off "
            "-c restore_command=\"cp /tmp/wal/%f %p\" "
            "-c recovery_target_name=bytemoot_drill -c recovery_target_action=promote",
            "start",
        )
        run("sh", "-ec", "for i in $(seq 1 45); do "
            'test "$(psql -h 127.0.0.1 -p 5433 -Atc "SELECT pg_is_in_recovery()")" = f '
            "&& exit 0; sleep 1; done; cat /tmp/recovery.log >&2; exit 1")
        query = "SELECT id, written_at FROM drill ORDER BY id"
        source = sql(query).splitlines()
        restored = sql(query, port="5433").splitlines()
        if [row.split("|", 1)[0] for row in source] != ["1", "2", "3"] or restored != source[:2]:
            raise RuntimeError(
                f"Unexpected recovery result: source={source!r}, restored={restored!r}"
            )
        role_restored = sql(
            "SELECT pg_has_role('drill_audit_op', 'bytemoot_audit_maintenance', 'member')",
            port="5433",
        )
        if role_restored != "t":
            raise RuntimeError(
                f"Audit maintenance role membership lost after PITR: {role_restored!r}"
            )
        print(
            f"PITR passed in {time.monotonic() - started:.2f}s "
            "from recovery startup (role memberships intact)."
        )
        print(f"Latest recovered fixture row: {restored[-1]}; excluded fixture row: {source[-1]}.")
    finally:
        docker("stop", container, capture=True)


if __name__ == "__main__":
    drill()
