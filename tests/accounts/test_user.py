import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction

from apps.accounts.models import User

pytestmark = pytest.mark.django_db


def test_registration_is_closed():
    with pytest.raises(PermissionDenied):
        User.objects.create_user("member", "member@example.com", "a-password")
    assert not User.objects.exists()


def test_superuser_normalizes_and_hashes_password():
    user = User.objects.create_superuser(" OWNER ", " Owner@EXAMPLE.com ", "a-password")
    assert user.username == "owner"
    assert user.email == "owner@example.com"
    assert user.check_password("a-password")
    assert user.status == User.Status.ACTIVE
    assert user.is_active and user.is_staff and user.is_superuser
    assert user.created_via == "ADMIN"


@pytest.mark.parametrize("username", ["ab", "bad-name", "汉字用户", "a" * 25])
def test_invalid_username_rejected(username):
    with pytest.raises(ValidationError):
        User.objects.create_superuser(username, "owner@example.com", "a-password")


def test_defaults_deny_login():
    user = User(username="member", email="member@example.com", created_via="EMAIL")
    assert not user.is_active
    assert user.status == User.Status.PENDING_VERIFICATION


def test_case_insensitive_email_unique_at_database():
    user = User.objects.create_superuser("owner", "owner@example.com", "a-password")
    other = User.objects.create_superuser("second", "second@example.com", "a-password")
    with pytest.raises(IntegrityError), transaction.atomic():
        User.objects.filter(pk=other.pk).update(email=user.email.upper())


@pytest.mark.parametrize(
    "changes",
    [{"status": "INVALID"}, {"username": "BAD"}, {"created_via": "UNKNOWN"}, {"email": ""}],
)
def test_database_rejects_invalid_values(changes):
    user = User.objects.create_superuser("owner", "owner@example.com", "a-password")
    with pytest.raises(IntegrityError), transaction.atomic():
        User.objects.filter(pk=user.pk).update(**changes)


def test_email_normalization_preserves_plus_and_idna():
    assert User.objects.normalize_email(" USER+tag@BÜCHER.de ") == "user+tag@xn--bcher-kva.de"


@pytest.mark.parametrize("changes", [{"status": "SUSPENDED"}, {"is_active": False}])
def test_database_rejects_status_login_mismatch(changes):
    user = User.objects.create_superuser("owner", "owner@example.com", "a-password")
    with pytest.raises(IntegrityError), transaction.atomic():
        User.objects.filter(pk=user.pk).update(**changes)
