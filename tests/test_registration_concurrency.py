import queue
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import pytest
from allauth.account.models import EmailAddress
from django.db import connection, connections, transaction

from apps.accounts.models import User
from apps.invitations.models import Invitation, Redemption
from apps.notifications.models import OutboxEvent
from apps.siteconfig.models import RegistrationPolicy

pytestmark = pytest.mark.django_db(transaction=True)
PASSWORD = "local-test-correct-horse-731!"


@pytest.fixture(autouse=True)
def invitation_keys(settings):
    settings.INVITATION_CURRENT_KEY_VERSION = 1
    settings.INVITATION_CODE_KEYS = {1: "a" * 64}
    settings.INVITATION_EMAIL_KEYS = {1: "b" * 64}


def test_one_use_invitation_has_one_winner_among_100_requests():
    from apps.accounts.services import RegistrationError, RegistrationService
    from apps.invitations.services import issue

    assert connection.vendor == "postgresql"
    with connection.cursor() as cursor:
        cursor.execute("SHOW max_connections")
        assert int(cursor.fetchone()[0]) >= 120, "Configure PostgreSQL max_connections >= 120"
    RegistrationPolicy.objects.update_or_create(pk=1, defaults={"mode": "INVITE_ONLY"})
    actor = User.objects.create_superuser("operator", "operator@example.com", PASSWORD)
    raw = issue(actor=actor)
    barrier = threading.Barrier(100, timeout=45)

    def attempt(index):
        connections.close_all()
        try:
            connection.ensure_connection()
            barrier.wait()
            try:
                RegistrationService.register_email(
                    username=f"member{index}",
                    email=f"member{index}@example.com",
                    password=PASSWORD,
                    invite_code=raw,
                )
                return "SUCCESS"
            except RegistrationError as exc:
                return exc.code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=100) as pool:
        results = list(pool.map(attempt, range(100)))
    assert Counter(results) == {"SUCCESS": 1, "INVITE_EXHAUSTED": 99}
    assert User.objects.filter(created_via="EMAIL").count() == 1
    assert EmailAddress.objects.count() == 1
    assert Redemption.objects.count() == 1
    assert Invitation.objects.get().uses == 1
    assert OutboxEvent.objects.filter(event_type="account.registered.v1").count() == 1


def wait_for_database_lock(pid):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        with connection.cursor() as cursor:
            cursor.execute("SELECT wait_event_type FROM pg_stat_activity WHERE pid = %s", [pid])
            row = cursor.fetchone()
        if row and row[0] == "Lock":
            return
        time.sleep(0.02)
    pytest.fail("Registration never waited for the locked database row")


@pytest.mark.parametrize(
    "new_mode,error",
    [
        ("CLOSED", "REGISTRATION_CLOSED"),
        ("INVITE_ONLY", "INVITE_REQUIRED"),
    ],
)
def test_policy_change_commits_before_waiting_registration(new_mode, error):
    from apps.accounts.services import RegistrationError, RegistrationService
    from apps.siteconfig.services import update_registration_policy

    RegistrationPolicy.objects.update_or_create(pk=1, defaults={"mode": "OPEN"})
    actor = User.objects.create_superuser("operator", "operator@example.com", PASSWORD)
    pid_queue = queue.Queue()

    def signup():
        connections.close_all()
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                pid_queue.put(cursor.fetchone()[0])
            try:
                RegistrationService.register_email(
                    username="member", email="member@example.com", password=PASSWORD
                )
                return "SUCCESS"
            except RegistrationError as exc:
                return exc.code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            RegistrationPolicy.objects.select_for_update().get(pk=1)
            future = pool.submit(signup)
            wait_for_database_lock(pid_queue.get(timeout=10))
            update_registration_policy(actor=actor, mode=new_mode, reason="Concurrency test")
        assert future.result(timeout=20) == error
    assert not User.objects.filter(created_via="EMAIL").exists()
    assert not EmailAddress.objects.exists()
    assert not Redemption.objects.exists()
    assert not OutboxEvent.objects.filter(event_type="account.registered.v1").exists()


def test_social_one_use_invitation_has_one_winner_among_100_requests():
    """F-08 (AUTH-012/013): 100-way concurrent OAuth signup contention on one invite."""
    from allauth.socialaccount.models import SocialAccount

    from apps.accounts.services import (
        RegistrationError,
        RegistrationService,
        VerifiedSocialIdentity,
    )
    from apps.invitations.services import issue

    assert connection.vendor == "postgresql"
    RegistrationPolicy.objects.update_or_create(
        pk=1, defaults={"mode": "INVITE_ONLY", "github_signup_enabled": True}
    )
    actor = User.objects.create_superuser("operator_social", "operator_s@example.com", PASSWORD)
    raw = issue(actor=actor)
    barrier = threading.Barrier(100, timeout=45)

    def attempt(index):
        connections.close_all()
        try:
            connection.ensure_connection()
            barrier.wait()
            try:
                RegistrationService.register_social(
                    identity=VerifiedSocialIdentity(
                        "github",
                        f"gh-sub-{index}",
                        f"social{index}@example.com",
                    ),
                    username=f"social{index}",
                    invite_code=raw,
                )
                return "SUCCESS"
            except RegistrationError as exc:
                return exc.code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=100) as pool:
        results = list(pool.map(attempt, range(100)))
    assert Counter(results) == {"SUCCESS": 1, "INVITE_EXHAUSTED": 99}
    assert User.objects.filter(created_via="GITHUB").count() == 1
    assert SocialAccount.objects.filter(provider="github").count() == 1
    assert Redemption.objects.count() == 1
    assert Invitation.objects.get().uses == 1
    assert OutboxEvent.objects.filter(event_type="account.registered.v1").count() == 1


@pytest.mark.parametrize(
    "new_mode,error",
    [
        ("CLOSED", "REGISTRATION_CLOSED"),
        ("INVITE_ONLY", "INVITE_REQUIRED"),
    ],
)
def test_social_policy_change_commits_before_waiting_registration(new_mode, error):
    """F-08 (AUTH-028): policy toggle during OAuth callback serializes on policy lock."""
    from allauth.socialaccount.models import SocialAccount

    from apps.accounts.services import (
        RegistrationError,
        RegistrationService,
        VerifiedSocialIdentity,
    )
    from apps.siteconfig.services import update_registration_policy

    RegistrationPolicy.objects.update_or_create(
        pk=1, defaults={"mode": "OPEN", "google_signup_enabled": True}
    )
    actor = User.objects.create_superuser("operator_sp", "operator_sp@example.com", PASSWORD)
    pid_queue = queue.Queue()

    def signup():
        connections.close_all()
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                pid_queue.put(cursor.fetchone()[0])
            try:
                RegistrationService.register_social(
                    identity=VerifiedSocialIdentity("google", "g-sub-lock", "glock@example.com"),
                    username="glockmember",
                )
                return "SUCCESS"
            except RegistrationError as exc:
                return exc.code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            RegistrationPolicy.objects.select_for_update().get(pk=1)
            future = pool.submit(signup)
            wait_for_database_lock(pid_queue.get(timeout=10))
            update_registration_policy(actor=actor, mode=new_mode, reason="Social concurrency test")
        assert future.result(timeout=20) == error
    assert not User.objects.filter(created_via="GOOGLE").exists()
    assert not SocialAccount.objects.filter(provider="google").exists()
    assert not Redemption.objects.exists()
    assert not OutboxEvent.objects.filter(event_type="account.registered.v1").exists()
