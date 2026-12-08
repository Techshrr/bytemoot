"""Exercise a logical backup and restore in an isolated, disposable database."""

import argparse
import subprocess
import time
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

MEDIA_KEY = "avatar/" + "a" * 32
MEDIA_BYTES = b"ByteMoot restore fixture"


def docker(*args, capture=False):
    return subprocess.run(
        ["docker", *args], check=True, text=True, capture_output=capture,
    ).stdout


def app(container, image, db, *args, media_directory=None):
    volumes = []
    if media_directory is not None:
        volumes = [
            "--volume", f"{media_directory}:/app/private/media:ro",
        ]
    docker(
        "run", "--rm", "--network", f"container:{container}", *volumes,
        "-e", "DJANGO_SETTINGS_MODULE=config.settings.test",
        "-e", "DB_HOST=127.0.0.1", "-e", "DB_PORT=5432", "-e", "DB_USER=postgres",
        "-e", f"DB_NAME={db}", image, "python", "manage.py", *args,
    )


def restore_archive(path, image=None, media_directory=None):
    with path.open("rb") as archive:
        container = docker(
            "run", "-d", "--rm", "--network", "none", "--tmpfs", "/var/lib/postgresql",
            "-e", "POSTGRES_HOST_AUTH_METHOD=trust", "-e", "POSTGRES_DB=restored",
            "postgres:18.6-bookworm", capture=True,
        ).strip()
        try:
            docker(
                "exec", container, "sh", "-ec",
                "for attempt in $(seq 1 45); do "
                "pg_isready -h 127.0.0.1 -U postgres -d restored && exit 0; "
                "sleep 1; done; exit 1",
            )
            started = time.monotonic()
            subprocess.run(
                ["docker", "exec", "-i", container, "pg_restore", "-U", "postgres",
                 "--exit-on-error", "--no-owner", "--no-privileges", "-d", "restored"],
                stdin=archive, check=True,
            )
            if image:
                app(container, image, "restored", "migrate", "--check")
            if media_directory is not None:
                app(
                    container, image, "restored", "verify_media_objects",
                    media_directory=media_directory,
                )
            print(f"Archive restored in {time.monotonic() - started:.2f}s.")
        finally:
            docker("stop", container, capture=True)


def drill(image, rollback_image=None):
    container = docker(
        "run", "-d", "--rm", "--network", "none", "--tmpfs", "/var/lib/postgresql",
        "-e", "POSTGRES_HOST_AUTH_METHOD=trust", "-e", "POSTGRES_DB=source",
        "postgres:18.6-bookworm", capture=True,
    ).strip()
    try:
        for _ in range(45):
            probe = subprocess.run(
                ["docker", "exec", container, "pg_isready", "-h", "127.0.0.1",
                 "-U", "postgres", "-d", "source"],
                capture_output=True,
            )
            if probe.returncode == 0:
                break
            time.sleep(1)
        else:
            raise RuntimeError("Disposable PostgreSQL did not become ready.")
        app(container, image, "source", "migrate", "--noinput")
        app(
            container, image, "source", "shell", "-c",
            "from apps.accounts.models import User; from apps.nodes.models import Group, Node; "
            "from apps.discussions.services import publish_reply, publish_topic; "
            "from apps.media.models import Asset; "
            "from django.core.management import call_command; "
            "author = User.objects.create_superuser('drill', 'drill@example.com', 'test-only'); "
            "Asset.objects.create(owner=author, purpose='AVATAR', status='ACTIVE', "
            f"storage_key={MEDIA_KEY!r}, mime_type='image/png', size_bytes={len(MEDIA_BYTES)}, "
            f"sha256={sha256(MEDIA_BYTES).hexdigest()!r}); "
            "group = Group.objects.create(slug='drill', name='Drill'); "
            "node = Node.objects.create(group=group, slug='drill', name='Drill'); "
            "topic = publish_topic(author_id=author.pk, node_id=node.pk, "
            "title='Drill', body_md='Sample'); "
            "publish_reply(author_id=author.pk, node_id=node.pk, topic_id=topic.pk, "
            "body_md='Sample reply'); "
            "call_command('configure_node', 'node', 'drill', rename_to='restored-node', "
            "actor=author.username, reason='Restore fixture', group='drill', name='Drill', "
            "status='ACTIVE', sort_order=0)",
        )
        docker("exec", container, "pg_dump", "-U", "postgres", "-Fc", "-f", "/tmp/drill.dump",
               "source")
        started = time.monotonic()
        docker("exec", container, "createdb", "-U", "postgres", "restored")
        docker("exec", container, "pg_restore", "-U", "postgres", "--exit-on-error",
               "--no-owner", "-d", "restored", "/tmp/drill.dump")
        app(container, image, "restored", "migrate", "--check")
        # Verify append-only triggers survived pg_restore and block non-member GUC tampering.
        docker(
            "exec", "-u", "postgres", container, "psql", "-d", "restored", "-v", "ON_ERROR_STOP=1",
            "-c",
            "DO $$ BEGIN "
            "  CREATE ROLE drill_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT; "
            "  GRANT USAGE ON SCHEMA public TO drill_app; "
            "  GRANT SELECT, INSERT, UPDATE, DELETE ON public.siteconfig_change_log TO drill_app; "
            "END $$;",
        )
        blocked_probe = subprocess.run(
            [
                "docker", "exec", "-u", "postgres", container, "psql", "-h", "127.0.0.1",
                "-U", "drill_app", "-d", "restored", "-v", "ON_ERROR_STOP=1",
                "-c", "BEGIN; SET LOCAL bytemoot.allow_audit_maintenance = 'on'; "
                      "DELETE FROM siteconfig_change_log; COMMIT;",
            ],
            capture_output=True, text=True, check=False,
        )
        if blocked_probe.returncode == 0 or "append-only" not in blocked_probe.stderr:
            raise RuntimeError(
                f"Restored trigger failed to block unauthorized GUC delete: {blocked_probe.stderr}"
            )
        print("Restored append-only trigger blocked unauthorized GUC tampering as expected.")
        with TemporaryDirectory(prefix="bytemoot-drill-media-") as directory:
            media = Path(directory).resolve()
            # The disposable fixture is mounted read-only by the non-root application user.
            media.chmod(0o755)
            fixture = media / MEDIA_KEY
            fixture.parent.mkdir(mode=0o755)
            fixture.write_bytes(MEDIA_BYTES)
            fixture.chmod(0o644)
            app(container, image, "restored", "verify_media_objects", media_directory=media)
            # Keep the size intact so only the checksum can identify the damaged copy.
            fixture.write_bytes(b"X" + MEDIA_BYTES[1:])
            try:
                app(container, image, "restored", "verify_media_objects", media_directory=media)
            except subprocess.CalledProcessError as error:
                if error.returncode != 1:
                    raise
                print("Restored media verification rejected the damaged fixture as expected.")
            else:
                raise RuntimeError("Restored media verification accepted a damaged object.")
        if rollback_image:
            app(container, rollback_image, "restored", "migrate", "--check")
            app(
                container, rollback_image, "restored", "shell", "-c",
                "from django.test import Client; from django.urls import reverse; "
                "from apps.discussions.models import Topic; "
                "from apps.discussions.services import publish_reply; "
                "topic = Topic.objects.get(title='Drill'); "
                "response = Client().get(reverse('topic-detail', args=[topic.pk])); "
                "assert response.status_code == 200 and b'Sample reply' in response.content; "
                "reply = publish_reply(author_id=topic.author_id, node_id=topic.node_id, "
                "topic_id=topic.pk, body_md='Reply from rollback image'); "
                "assert reply.floor_no == 2",
            )
            print("Rollback image displayed the restored topic and published another reply.")
        expected_bodies = ["Sample reply"]
        if rollback_image:
            expected_bodies.append("Reply from rollback image")
        app(
            container, image, "restored", "shell", "-c",
            "from apps.discussions.models import ReplyRevision, TopicRevision; "
            "from apps.siteconfig.models import RegistrationPolicy; "
            "from apps.nodes.models import NodeSlugAlias; "
            "from apps.notifications.models import OutboxEvent; "
            "revision = TopicRevision.objects.select_related("
            "'topic__node__group', 'editor').get(); "
            "assert revision.body_md == 'Sample' and revision.version == 1; "
            "assert revision.topic.node.group.slug == 'drill'; "
            "assert revision.topic.node.slug == 'restored-node'; "
            "assert NodeSlugAlias.objects.get(pk='drill').node_id == revision.topic.node_id; "
            "assert revision.editor_id == revision.topic.author_id; "
            "replies = list(revision.topic.replies.order_by('floor_no')); "
            f"assert [reply.body_md for reply in replies] == {expected_bodies!r}; "
            "assert [reply.floor_no for reply in replies] == list(range(1, len(replies) + 1)); "
            "assert all(ReplyRevision.objects.get(reply=reply, version=1).body_md == reply.body_md "
            "for reply in replies); "
            "assert revision.topic.reply_count == len(replies); "
            "assert revision.topic.next_floor_no == len(replies) + 1; "
            "events = OutboxEvent.objects.filter(event_type='discussion.reply_created.v1'); "
            "assert events.count() == len(replies); "
            "assert all(events.filter(aggregate_id=reply.pk, status=OutboxEvent.Status.PENDING, "
            "payload={'reply_id': reply.pk, 'topic_id': revision.topic_id}).exists() "
            "for reply in replies); "
            "assert RegistrationPolicy.objects.get(pk=1).mode == 'CLOSED'",
        )
        print(f"Restore drill passed in {time.monotonic() - started:.2f}s after dump creation.")
    finally:
        docker("stop", container, capture=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", help="Local ByteMoot image used for migration verification.")
    parser.add_argument("--archive", type=Path, help="Restore an existing PostgreSQL custom dump.")
    parser.add_argument("--media-directory", type=Path, help="Verify a paired media export.")
    parser.add_argument("--rollback-image", help="Older ByteMoot image for the fixture drill.")
    options = parser.parse_args()
    if options.image is None and options.archive is None:
        parser.error("provide --image, --archive, or both")
    if options.archive is not None and options.rollback_image is not None:
        parser.error("--rollback-image requires the synthetic fixture drill")
    media = options.media_directory
    if media is not None:
        if not options.archive or not options.image or not media.is_dir():
            parser.error("--media-directory requires --archive, --image and an existing directory")
        media = media.resolve()
    if options.archive is not None:
        restore_archive(options.archive, options.image, media)
    else:
        drill(options.image, options.rollback_image)
