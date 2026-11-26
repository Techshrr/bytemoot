from unittest.mock import patch

import pytest
from allauth.account.models import EmailAddress
from django.core import signing
from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.services import RegistrationService
from apps.accounts.verification import (
    TOKEN_MAX_AGE,
    EmailVerificationError,
    confirm_email_verification,
    issue_email_verification,
)
from apps.siteconfig.models import RegistrationPolicy

pytestmark = pytest.mark.django_db


@pytest.fixture
def signup():
    RegistrationPolicy.objects.update_or_create(pk=1, defaults={"mode": "OPEN"})
    user = RegistrationService.register_email(
        username="member", email="member@example.com", password="test-only-password-923!",
    )
    RegistrationPolicy.objects.filter(pk=1).update(mode="CLOSED")
    recipient, token = issue_email_verification(user.pk)
    assert recipient == user.email
    return user, token


def test_confirmation_activates_even_when_signup_closed_and_cannot_repeat(signup):
    user, token = signup
    confirm_email_verification(token)
    user.refresh_from_db()
    assert user.status == User.Status.ACTIVE
    assert user.is_active
    assert EmailAddress.objects.get(user=user).verified
    with pytest.raises(EmailVerificationError):
        confirm_email_verification(token)


@pytest.mark.parametrize("case", ["expired", "tampered", "changed_email", "suspended"])
def test_confirmation_rejects_invalid_or_stale_credentials(signup, case):
    user, token = signup
    issued = signing.b62_decode(token.split(":")[-2])
    if case == "tampered":
        token += "x"
    elif case == "changed_email":
        User.objects.filter(pk=user.pk).update(email="different@example.com")
        EmailAddress.objects.filter(user=user).update(email="different@example.com")
    elif case == "suspended":
        User.objects.filter(pk=user.pk).update(status=User.Status.SUSPENDED)
    now = issued + TOKEN_MAX_AGE + 1 if case == "expired" else issued
    with patch("django.core.signing.time.time", return_value=now):
        with pytest.raises(EmailVerificationError):
            confirm_email_verification(token)
    user.refresh_from_db()
    assert not user.is_active
    assert not EmailAddress.objects.get(user=user).verified


def test_activation_failure_rolls_back_email_verification(signup):
    user, token = signup
    with patch.object(User, "save", side_effect=RuntimeError("injected")):
        with pytest.raises(RuntimeError, match="injected"):
            confirm_email_verification(token)
    assert not EmailAddress.objects.get(user=user).verified
    assert confirm_email_verification(token).is_active


def test_confirmation_page_requires_csrf_protected_post(signup):
    user, token = signup
    client = Client(enforce_csrf_checks=True)
    url = reverse("verify-email")
    response = client.get(url)
    assert response.status_code == 200
    assert response["Referrer-Policy"] == "no-referrer"
    assert "no-store" in response["Cache-Control"]
    assert client.post(url, {"token": token}).status_code == 403
    user.refresh_from_db()
    assert not user.is_active
    csrf = client.cookies["csrftoken"].value
    assert client.post(url, {"token": token}, HTTP_X_CSRFTOKEN=csrf).status_code == 200
    user.refresh_from_db()
    assert user.is_active
    response = client.post(url, {"token": token}, HTTP_X_CSRFTOKEN=csrf)
    assert response.status_code == 400
    assert token.encode() not in response.content


def test_email_login_requires_activation_even_when_signup_is_closed(client, signup):
    user, token = signup
    url = reverse("login")
    credentials = {"email": " MEMBER@EXAMPLE.com ", "password": "test-only-password-923!"}
    with patch("apps.web.views._auth_budget", return_value=True):
        pending = client.post(url, credentials)
        missing = client.post(url, {**credentials, "email": "missing@example.com"})
        assert pending.status_code == missing.status_code == 400
        assert pending.context["message"] == missing.context["message"]
        assert "_auth_user_id" not in client.session
        confirm_email_verification(token)
        assert client.post(url, credentials).status_code == 302
    assert client.session["_auth_user_id"] == str(user.pk)
    assert client.get(reverse("logout")).status_code == 405
    assert client.post(reverse("logout")).status_code == 302
    assert "_auth_user_id" not in client.session
