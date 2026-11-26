import importlib

import pytest
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.models.deletion import RestrictedError

from apps.accounts.models import User
from apps.invitations.models import Invitation, Redemption
from apps.notifications.models import OutboxEvent
from apps.siteconfig.models import ChangeLog, RegistrationPolicy


@pytest.mark.django_db
def test_policy_seed_is_closed_and_preserves_existing_policy():
    migration = importlib.import_module('apps.siteconfig.migrations.0002_seed_closed_policy')
    historical_apps = MigrationExecutor(connection).loader.project_state(
        [('siteconfig', '0001_initial')]
    ).apps
    RegistrationPolicy.objects.all().delete()
    with connection.schema_editor() as editor:
        migration.seed_closed_policy(historical_apps, editor)
        policy = RegistrationPolicy.objects.get(pk=1)
        assert policy.mode == 'CLOSED'
        assert policy.email_signup_enabled is True
        assert policy.google_signup_enabled is False
        assert policy.github_signup_enabled is False
        assert policy.version == 1
        RegistrationPolicy.objects.filter(pk=1).update(mode='INVITE_ONLY', version=7)
        migration.seed_closed_policy(historical_apps, editor)
    policy.refresh_from_db()
    assert policy.mode == 'INVITE_ONLY'
    assert policy.version == 7


@pytest.fixture
def issuer(db):
    return User.objects.create_superuser('issuer', 'issuer@example.com', 'test-secret')


@pytest.fixture
def invitation(issuer):
    return Invitation.objects.create(issuer=issuer, code_digest='a' * 64)


@pytest.mark.django_db
@pytest.mark.parametrize('values', [{'id': 2}, {'id': 1, 'mode': 'INVALID'}])
def test_policy_database_constraints(values):
    RegistrationPolicy.objects.all().delete()
    with pytest.raises(IntegrityError), transaction.atomic():
        RegistrationPolicy.objects.create(**values)


@pytest.mark.parametrize('values', [
    {'max_uses': 0}, {'uses': -1}, {'uses': 2}, {'state': 'INVALID'},
])
def test_invitation_database_constraints(invitation, values):
    with pytest.raises(IntegrityError), transaction.atomic():
        Invitation.objects.filter(pk=invitation.pk).update(**values)
    invitation.refresh_from_db()
    assert invitation.uses == 0
    assert invitation.max_uses == 1


def test_invitation_digest_is_unique(invitation, issuer):
    with pytest.raises(IntegrityError), transaction.atomic():
        Invitation.objects.create(issuer=issuer, code_digest=invitation.code_digest)


def test_redemption_user_is_unique_and_references_are_protected(invitation, issuer):
    user = User.objects.create_superuser('member', 'member@example.com', 'test-secret')
    Redemption.objects.create(invitation=invitation, user=user, channel='EMAIL')
    with pytest.raises(IntegrityError), transaction.atomic():
        Redemption.objects.create(invitation=invitation, user=user, channel='EMAIL')
    for obj in (invitation, user, issuer):
        with pytest.raises(RestrictedError):
            obj.delete()


def test_redemption_rejects_unknown_channel(invitation, issuer):
    with pytest.raises(IntegrityError), transaction.atomic():
        Redemption.objects.create(invitation=invitation, user=issuer, channel='UNKNOWN')


@pytest.mark.django_db
@pytest.mark.parametrize('values', [{'attempts': -1}, {'status': 'UNKNOWN'}])
def test_outbox_database_constraints(values):
    with pytest.raises(IntegrityError), transaction.atomic():
        OutboxEvent.objects.create(
            event_type='test.v1', aggregate_type='user', aggregate_id=1,
            idempotency_key='test', **values,
        )


@pytest.mark.django_db
def test_outbox_idempotency_key_is_unique():
    values = dict(event_type='test.v1', aggregate_type='user', aggregate_id=1,
                  idempotency_key='test')
    event = OutboxEvent.objects.create(**values)
    assert event.status == 'PENDING'
    assert event.attempts == 0
    with pytest.raises(IntegrityError), transaction.atomic():
        OutboxEvent.objects.create(**values)


def test_change_audit_survives_actor_deletion(issuer):
    audit = ChangeLog.objects.create(actor=issuer, subject='registration_policy', reason='test')
    issuer.delete()
    audit.refresh_from_db()
    assert audit.actor_id is None
