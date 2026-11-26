"""AUTH-033: Verify uniqueness, transaction atomicity, and permanent User ID stability
across third-party django-allauth (account & socialaccount) migration updates."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

from apps.accounts.models import User
from apps.accounts.services import (
    RegistrationError,
    RegistrationService,
    VerifiedSocialIdentity,
    find_social_login,
)
from apps.discussions.models import Topic
from apps.discussions.services import publish_topic
from apps.invitations.models import Invitation, Redemption
from apps.invitations.services import issue
from apps.nodes.models import Group, Node
from apps.notifications.models import OutboxEvent
from apps.siteconfig.models import RegistrationPolicy


@pytest.mark.django_db(transaction=True)
def test_auth_033_allauth_migrations_preserve_uniqueness_transactions_and_user_ids(settings):
    settings.INVITATION_CURRENT_KEY_VERSION = 1
    settings.INVITATION_CODE_KEYS = {1: "auth033-test-invitation-code-key-32bytes!"}
    settings.INVITATION_EMAIL_KEYS = {1: "auth033-test-invitation-email-key-32bytes!"}
    RegistrationPolicy.objects.update_or_create(
        pk=1,
        defaults={
            "mode": RegistrationPolicy.Mode.INVITE_ONLY,
            "email_signup_enabled": True,
            "google_signup_enabled": True,
            "github_signup_enabled": True,
        },
    )
    admin = User.objects.create_superuser(
        "mig_admin", "mig_admin@example.test", "AdminPassw0rd!2026"
    )
    group = Group.objects.create(slug="ops", name="Ops")
    node = Node.objects.create(group=group, slug="general", name="General")

    code_email = issue(actor=admin, max_uses=1, note="auth033-email")
    code_google = issue(actor=admin, max_uses=1, note="auth033-google")
    code_github = issue(actor=admin, max_uses=1, note="auth033-github")
    code_rollback = issue(actor=admin, max_uses=1, note="auth033-rollback")
    inv_rollback = Invitation.objects.get(note="auth033-rollback")

    email_user = RegistrationService.register_email(
        username="mig_email",
        email="mig_email@example.test",
        password="ValidPassw0rd!2026",
        invite_code=code_email,
    )
    google_user = RegistrationService.register_social(
        identity=VerifiedSocialIdentity("google", "sub-auth033-g1", "mig_google@example.test"),
        username="mig_google",
        invite_code=code_google,
    )
    github_user = RegistrationService.register_social(
        identity=VerifiedSocialIdentity("github", "uid-auth033-gh1", "mig_github@example.test"),
        username="mig_github",
        invite_code=code_github,
    )
    topic = publish_topic(
        author_id=google_user.id,
        node_id=node.id,
        title="AUTH-033 Stability Topic",
        body_md="Verifying User ID stability across allauth migrations.",
    )

    before_users = list(
        User.objects.order_by("id").values_list("id", "username", "email", "created_via")
    )
    before_socials = list(
        SocialAccount.objects.order_by("id").values_list("id", "user_id", "provider", "uid")
    )
    before_emails = list(
        EmailAddress.objects.order_by("id").values_list(
            "id", "user_id", "email", "primary", "verified"
        )
    )
    before_redemptions = list(
        Redemption.objects.order_by("id").values_list("id", "invitation_id", "user_id")
    )
    before_topic_author = (topic.id, topic.author_id)

    # Replay third-party django-allauth migrations against populated PostgreSQL tables.
    executor = MigrationExecutor(connection)
    try:
        executor.migrate(
            [
                ("account", "0008_emailaddress_unique_primary_email_fixup"),
                ("socialaccount", "0005_socialtoken_nullable_app"),
            ]
        )
        executor.loader.build_graph()
        executor.migrate(
            [
                ("account", "0009_emailaddress_unique_primary_email"),
                ("socialaccount", "0006_alter_socialaccount_extra_data"),
            ]
        )
    finally:
        executor.loader.build_graph()
        executor.migrate(
            [
                ("account", "0009_emailaddress_unique_primary_email"),
                ("socialaccount", "0006_alter_socialaccount_extra_data"),
            ]
        )

    # 1. Permanent User ID stability and foreign key preservation.
    assert (
        list(User.objects.order_by("id").values_list("id", "username", "email", "created_via"))
        == before_users
    )
    assert (
        list(SocialAccount.objects.order_by("id").values_list("id", "user_id", "provider", "uid"))
        == before_socials
    )
    assert (
        list(
            EmailAddress.objects.order_by("id").values_list(
                "id", "user_id", "email", "primary", "verified"
            )
        )
        == before_emails
    )
    assert (
        list(Redemption.objects.order_by("id").values_list("id", "invitation_id", "user_id"))
        == before_redemptions
    )
    refreshed_topic = Topic.objects.get(pk=topic.id)
    assert (refreshed_topic.id, refreshed_topic.author_id) == before_topic_author

    # 2. Database uniqueness constraints remain strictly enforced after migration update.
    with pytest.raises(IntegrityError), transaction.atomic():
        SocialAccount.objects.create(
            user=github_user, provider="google", uid="sub-auth033-g1"
        )
    with pytest.raises(IntegrityError), transaction.atomic():
        EmailAddress.objects.create(
            user=google_user,
            email="second_primary@example.test",
            primary=True,
            verified=True,
        )
    with pytest.raises(IntegrityError), transaction.atomic():
        EmailAddress.objects.create(
            user=github_user,
            email="mig_google@example.test",
            primary=False,
            verified=True,
        )

    # 3. Transactional registration gate, rollback atomicity, and no email auto-merge.
    with pytest.raises(RegistrationError):
        RegistrationService.register_social(
            identity=VerifiedSocialIdentity("google", "sub-auth033-noinv", "noinv@example.test"),
            username="noinv_user",
        )
    assert not User.objects.filter(username="noinv_user").exists()

    # Matching email with unbound provider must NOT auto-merge.
    with pytest.raises(RegistrationError):
        RegistrationService.register_social(
            identity=VerifiedSocialIdentity("github", "uid-unlinked-match", email_user.email),
            username="collision_user",
            invite_code=code_rollback,
        )
    assert not SocialAccount.objects.filter(uid="uid-unlinked-match").exists()

    # Downstream Outbox write failure rolls back User, SocialAccount, EmailAddress, and Invitation.
    with (
        patch.object(OutboxEvent.objects, "create", side_effect=RuntimeError("simulated outbox")),
        pytest.raises(RuntimeError, match="simulated outbox"),
    ):
        RegistrationService.register_social(
            identity=VerifiedSocialIdentity("github", "uid-rollback-1", "rollback@example.test"),
            username="rollback_user",
            invite_code=code_rollback,
        )
    assert not User.objects.filter(username="rollback_user").exists()
    assert not SocialAccount.objects.filter(uid="uid-rollback-1").exists()
    assert not EmailAddress.objects.filter(email="rollback@example.test").exists()
    inv_rollback.refresh_from_db()
    assert inv_rollback.uses == 0

    # Existing bound identities still resolve to identical permanent User IDs even in CLOSED mode.
    RegistrationPolicy.objects.filter(pk=1).update(mode=RegistrationPolicy.Mode.CLOSED)
    assert (
        find_social_login(
            VerifiedSocialIdentity("google", "sub-auth033-g1", "mig_google@example.test")
        ).id
        == google_user.id
    )
    assert (
        find_social_login(
            VerifiedSocialIdentity("github", "uid-auth033-gh1", "mig_github@example.test")
        ).id
        == github_user.id
    )
