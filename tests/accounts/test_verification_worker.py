import json
from datetime import timedelta
from email import policy
from email.parser import BytesParser
from io import StringIO
from socket import socket
from socketserver import StreamRequestHandler, TCPServer
from threading import Thread
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
from django.core import mail
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client
from django.utils import timezone

from apps.accounts.services import RegistrationService, VerifiedSocialIdentity
from apps.accounts.verification import confirm_email_verification
from apps.notifications.models import OutboxEvent
from apps.notifications.retry import MAX_ATTEMPTS
from apps.notifications.worker import process_next_registration
from apps.siteconfig.models import ChangeLog, RegistrationPolicy

pytestmark = pytest.mark.django_db
ORIGIN = "https://bytemoot.example"


@pytest.mark.django_db(transaction=True)
def test_worker_command_retries_and_delivers_after_local_smtp_recovers(registered_user, settings):
    messages = []

    class Receiver(StreamRequestHandler):
        def handle(self):
            self.wfile.write(b"220 loopback test SMTP\r\n")
            for line in self.rfile:
                verb = line.split(maxsplit=1)[0].upper()
                if verb == b"DATA":
                    self.wfile.write(b"354 End with a dot\r\n")
                    message = []
                    for part in self.rfile:
                        if part == b".\r\n":
                            break
                        message.append(part)
                    messages.append(b"".join(message))
                elif verb == b"QUIT":
                    self.wfile.write(b"221 Bye\r\n")
                    return
                self.wfile.write(b"250 OK\r\n")

    with TCPServer(("127.0.0.1", 0), Receiver, bind_and_activate=False) as receiver:
        receiver.server_bind()
        settings.EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
        settings.EMAIL_HOST, settings.EMAIL_PORT = receiver.server_address
        settings.EMAIL_HOST_USER = settings.EMAIL_HOST_PASSWORD = ""
        settings.EMAIL_USE_TLS = settings.EMAIL_USE_SSL = False
        settings.EMAIL_TIMEOUT = 2
        call_command("run_verification_worker", origin=ORIGIN, once=True)
        event = OutboxEvent.objects.get()
        assert event.status == OutboxEvent.Status.PENDING and event.attempts == 1
        assert event.next_attempt_at > timezone.now()
        registered_user.refresh_from_db()
        assert not registered_user.is_active

        receiver.server_activate()
        worker = Thread(target=receiver.serve_forever, daemon=True)
        worker.start()
        try:
            call_command("run_verification_worker", origin=ORIGIN, once=True)
            assert not messages
            OutboxEvent.objects.filter(pk=event.pk).update(next_attempt_at=timezone.now())
            call_command("run_verification_worker", origin=ORIGIN, once=True)
            call_command("run_verification_worker", origin=ORIGIN, once=True)
        finally:
            receiver.shutdown()
            worker.join()
    message, = messages
    decoded = BytesParser(policy=policy.default).parsebytes(message)
    assert decoded["To"] == registered_user.email
    event.refresh_from_db()
    assert event.status == OutboxEvent.Status.DONE and event.attempts == 2
    assert type(registered_user).objects.count() == 1
    assert OutboxEvent.objects.count() == 1
    plain_part = decoded.get_body(preferencelist=("plain",))
    html_part = decoded.get_body(preferencelist=("html",))
    assert plain_part is not None and html_part is not None
    link_line = next(
        line.strip()
        for line in plain_part.get_content().splitlines()
        if line.startswith(ORIGIN)
    )
    link = urlsplit(link_line)
    assert f"{link.scheme}://{link.netloc}" == ORIGIN
    assert link.path == "/accounts/verify-email/" and not link.query
    token = parse_qs(link.fragment)["token"][0]
    browser = Client(enforce_csrf_checks=True)
    response = browser.get(link.path)
    assert response.status_code == 200 and token.encode() not in response.content
    assert browser.post(link.path, {"token": token}).status_code == 403
    registered_user.refresh_from_db()
    assert not registered_user.is_active
    headers = {"X-CSRFToken": browser.cookies["csrftoken"].value}
    assert browser.post(link.path, {"token": token}, headers=headers).status_code == 200
    registered_user.refresh_from_db()
    assert registered_user.is_active
    assert browser.post(link.path, {"token": token}, headers=headers).status_code == 400


def test_smtp_connection_loss_preserves_event_and_registration(registered_user, settings):
    healthy_backend = settings.EMAIL_BACKEND
    with socket() as unavailable:
        unavailable.bind(("127.0.0.1", 0))
        settings.EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
        settings.EMAIL_HOST = "127.0.0.1"
        settings.EMAIL_PORT = unavailable.getsockname()[1]
        settings.EMAIL_TIMEOUT = 1
        assert process_next_registration(ORIGIN)
    event = OutboxEvent.objects.get()
    assert event.status == OutboxEvent.Status.PENDING
    assert event.attempts == 1 and event.next_attempt_at > timezone.now()
    assert event.locked_by is None and event.lease_expires_at is None
    registered_user.refresh_from_db()
    assert not registered_user.is_active

    settings.EMAIL_BACKEND = healthy_backend
    OutboxEvent.objects.filter(pk=event.pk).update(next_attempt_at=timezone.now())
    assert process_next_registration(ORIGIN)
    event.refresh_from_db()
    assert event.status == OutboxEvent.Status.DONE and event.attempts == 2
    message, = mail.outbox
    assert message.to == [registered_user.email]
    link_line = next(line.strip() for line in message.body.splitlines() if line.startswith(ORIGIN))
    token = parse_qs(urlsplit(link_line).fragment)["token"][0]
    assert confirm_email_verification(token).pk == registered_user.pk


def test_retry_outbox_requeues_only_failed_events_and_records_change():
    event = OutboxEvent.objects.create(
        aggregate_type="account", aggregate_id=1, idempotency_key="failed-registration",
        event_type="account.registered.v1", status=OutboxEvent.Status.FAILED,
        attempts=MAX_ATTEMPTS, next_attempt_at=timezone.now() + timedelta(hours=1),
    )
    options = {"reason": "SMTP restored", "stdout": StringIO()}
    call_command("retry_outbox", str(event.pk), **options)
    event.refresh_from_db()
    assert event.status == OutboxEvent.Status.PENDING
    assert event.attempts == 0
    assert event.next_attempt_at <= timezone.now()
    assert event.idempotency_key == "failed-registration"
    with pytest.raises(CommandError, match="supported failed"):
        call_command("retry_outbox", str(event.pk), **options)
    change = ChangeLog.objects.get(subject="outbox.retry")
    assert change.old_values["attempts"] == MAX_ATTEMPTS
    assert change.new_values["event_id"] == str(event.pk)
    assert change.reason == "SMTP restored"


def test_check_outbox_reports_due_age_and_alerts_on_unknown_events(tmp_path):
    now = timezone.now()
    for key, event, offset in [
        ("due", "account.registered.v1", -30),
        ("future", "discussion.reply_created.v1", 60),
        ("other", "unhandled.v1", -600),
    ]:
        OutboxEvent.objects.create(
            aggregate_type="test", aggregate_id=1, idempotency_key=key,
            event_type=event, next_attempt_at=now + timedelta(seconds=offset),
        )
    # F-07: Unknown pending event types MUST raise alert and expose unknown_pending metric.
    output = StringIO()
    with pytest.raises(CommandError, match="Outbox requires attention"):
        call_command("check_outbox", max_due_age=300, stdout=output)
    summary = json.loads(output.getvalue())
    assert summary["unknown_pending"] == 1
    assert summary["pending"] == 2
    assert summary["due"] == 1
    assert summary["oldest_due_age_seconds"] >= 30
    assert summary["workers"]["mail"]["due"] == 1
    assert summary["workers"]["notification"]["pending"] == 1
    assert summary["workers"]["notification"]["due"] == 0

    # After removing the unknown orphan event, normal checks succeed and emit Prometheus output.
    OutboxEvent.objects.filter(event_type="unhandled.v1").delete()
    output = StringIO()
    call_command("check_outbox", format="prometheus", max_due_age=300, stdout=output)
    assert '# TYPE bytemoot_outbox_due gauge' in output.getvalue()
    assert 'bytemoot_outbox_due{worker="mail"} 1' in output.getvalue()
    assert 'bytemoot_outbox_due{worker="notification"} 0' in output.getvalue()
    assert 'bytemoot_outbox_unknown_pending 0' in output.getvalue()
    with pytest.raises(CommandError, match="Outbox requires attention"):
        call_command("check_outbox", max_due_age=30, stdout=StringIO())
    snapshot = tmp_path / "outbox.prom"
    snapshot.write_text("old snapshot", encoding="utf-8")
    with pytest.raises(CommandError, match="Outbox requires attention"):
        call_command("check_outbox", format="prometheus", output_file=snapshot, max_due_age=30)
    assert 'bytemoot_outbox_due{worker="mail"} 1' in snapshot.read_text(encoding="utf-8")
    assert list(tmp_path.iterdir()) == [snapshot]


@pytest.fixture
def registered_user():
    RegistrationPolicy.objects.update_or_create(pk=1, defaults={"mode": "OPEN"})
    return RegistrationService.register_email(
        username="member", email="member@example.com", password="test-only-password-923!",
    )


def test_worker_delivers_confirmation_link_for_registered_user(registered_user):
    assert process_next_registration(ORIGIN)
    assert not process_next_registration(ORIGIN)
    message, = mail.outbox
    assert message.to == [registered_user.email]
    assert "忽略" in message.body
    link_line = next(line.strip() for line in message.body.splitlines() if line.startswith(ORIGIN))
    url = urlsplit(link_line)
    assert url.path == "/accounts/verify-email/"
    assert confirm_email_verification(parse_qs(url.fragment)["token"][0]).pk == registered_user.pk
    assert OutboxEvent.objects.get().status == OutboxEvent.Status.DONE


def test_resend_is_private_and_deduplicated(client, registered_user):
    RegistrationPolicy.objects.filter(pk=1).update(mode="CLOSED")
    url = "/accounts/resend-verification/"
    with patch("apps.web.views._auth_budget", return_value=True):
        known = client.post(url, {"email": registered_user.email})
        unknown = client.post(url, {"email": "unknown@example.com"})
        client.post(url, {"email": registered_user.email})
    assert known.status_code == unknown.status_code == 200
    assert known.context["message"] == unknown.context["message"]
    assert OutboxEvent.objects.filter(event_type="account.verification_requested.v1").count() == 1
    assert process_next_registration(ORIGIN)
    assert process_next_registration(ORIGIN)
    assert all(message.to == [registered_user.email] for message in mail.outbox)
    assert len(mail.outbox) == 2


def test_worker_recovers_expired_lease_and_retries_delivery(registered_user):
    event = OutboxEvent.objects.get()
    OutboxEvent.objects.filter(pk=event.pk).update(
        status=OutboxEvent.Status.PROCESSING, locked_by="stale",
        lease_expires_at=timezone.now(), attempts=MAX_ATTEMPTS - 2,
    )
    with (
        patch("apps.notifications.mail.send_mail", return_value=0),
        patch("apps.notifications.retry.randint", return_value=17) as jitter,
        patch("apps.notifications.worker.timezone.now", return_value=timezone.now()) as clock,
    ):
        assert process_next_registration(ORIGIN)
        event.refresh_from_db()
        assert event.status == OutboxEvent.Status.PENDING
        base = 30 * 2 ** (MAX_ATTEMPTS - 2)
        jitter.assert_called_once_with(0, base // 4)
        assert event.next_attempt_at == clock.return_value + timedelta(seconds=base + 17)
        assert not process_next_registration(ORIGIN)
        OutboxEvent.objects.filter(pk=event.pk).update(next_attempt_at=timezone.now())
        assert process_next_registration(ORIGIN)
    event.refresh_from_db()
    assert event.status == OutboxEvent.Status.FAILED
    assert event.attempts == MAX_ATTEMPTS


@pytest.mark.parametrize("channel", ["email", "github"])
def test_password_recovery_is_private_and_single_use(client, channel):
    from apps.accounts.verification import issue_email_verification

    RegistrationPolicy.objects.update_or_create(
        pk=1, defaults={"mode": "OPEN", "github_signup_enabled": True},
    )
    if channel == "email":
        registered_user = RegistrationService.register_email(
            username="member", email="member@example.com", password="test-only-password-923!",
        )
        _, token = issue_email_verification(registered_user.pk)
        confirm_email_verification(token)
    else:
        registered_user = RegistrationService.register_social(
            identity=VerifiedSocialIdentity("github", "123", "member@example.com"),
            username="member",
        )
        assert not registered_user.has_usable_password()
    RegistrationPolicy.objects.filter(pk=1).update(mode="CLOSED")
    with patch("apps.web.views._auth_budget", return_value=True):
        known = client.post("/accounts/recover/", {"email": registered_user.email})
        unknown = client.post("/accounts/recover/", {"email": "unknown@example.com"})
        client.post("/accounts/recover/", {"email": registered_user.email})
    assert known.status_code == unknown.status_code == 200
    assert known.context["message"] == unknown.context["message"]
    assert process_next_registration(ORIGIN)
    assert process_next_registration(ORIGIN)
    assert not process_next_registration(ORIGIN)
    message, = mail.outbox
    assert "30 分钟" in message.body and "忽略" in message.body
    reset_line = next(line.strip() for line in message.body.splitlines() if line.startswith(ORIGIN))
    url = urlsplit(reset_line)
    data = {
        "token": parse_qs(url.fragment)["token"][0],
        "password": "replacement-test-password-382!",
        "confirmation": "replacement-test-password-382!",
    }
    assert client.get(url.path).status_code == 200
    with patch("apps.web.views._auth_budget", return_value=True):
        assert client.post(url.path, data).status_code == 302
        assert client.post(url.path, data).status_code == 400
    registered_user.refresh_from_db()
    assert registered_user.check_password(data["password"])
    assert ChangeLog.objects.filter(actor=registered_user, subject="password_recovered").exists()
