from datetime import timedelta
from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.utils import timezone

from apps.accounts.models import SecurityEvent, User


@pytest.mark.django_db
def test_login_event_masks_ip_and_expires_from_private_history(client):
    user = User.objects.create_superuser("member", "member@example.com", "test-password!")
    other = User.objects.create_superuser("other", "other@example.com", "test-password!")
    with patch("apps.web.views._auth_budget", return_value=True):
        result = client.post(
            "/accounts/login/", {"email": user.email, "password": "test-password!"},
            REMOTE_ADDR="198.51.100.41",
        )
    assert result.status_code == 302
    event = SecurityEvent.objects.get(user=user)
    assert event.ip_net_masked == "198.51.100.0/24"
    assert b"198.51.100.0/24" in client.get("/accounts/security/").content
    client.force_login(other)
    assert b"198.51.100.0/24" not in client.get("/accounts/security/").content
    client.force_login(user)
    SecurityEvent.objects.filter(pk=event.pk).update(expires_at=timezone.now())
    assert b"198.51.100.0/24" not in client.get("/accounts/security/").content


@pytest.mark.django_db
def test_security_event_cleanup_only_removes_expired_records():
    now = timezone.now()
    for offset in (-2, -1, 1):
        SecurityEvent.objects.create(
            kind=SecurityEvent.Kind.EMAIL_VERIFIED, expires_at=now + timedelta(days=offset),
        )
    output = StringIO()
    call_command("purge_expired_security_events", stdout=output)
    assert "Expired security events: 2." in output.getvalue()
    assert SecurityEvent.objects.count() == 3
    call_command("purge_expired_security_events", apply=True, limit=1, stdout=output)
    assert SecurityEvent.objects.count() == 2
    call_command("purge_expired_security_events", apply=True, stdout=output)
    assert SecurityEvent.objects.get().expires_at > now
