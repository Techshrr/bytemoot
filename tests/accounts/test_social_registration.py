from time import time
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.internal import statekit
from allauth.socialaccount.models import SocialAccount, SocialLogin
from allauth.socialaccount.providers.oauth2.client import OAuth2Error
from cryptography.hazmat.primitives.asymmetric import rsa
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from requests.exceptions import Timeout

from apps.accounts.models import User
from apps.accounts.oauth_views import SignedGoogleAdapter
from apps.accounts.services import (
    RegistrationError,
    RegistrationService,
    VerifiedSocialIdentity,
    find_social_login,
)
from apps.accounts.social_adapter import ClosedSocialAccountAdapter, identity_from_callback
from apps.invitations.models import Invitation, Redemption
from apps.invitations.services import issue
from apps.notifications.models import OutboxEvent
from apps.siteconfig.models import ChangeLog, RegistrationPolicy


@pytest.mark.django_db
@pytest.mark.parametrize(("provider", "other"), [("google", "github"), ("github", "google")])
def test_oauth_state_is_bound_to_browser_provider_and_expiry(
    client, settings, monkeypatch, provider, other,
):
    settings.SOCIALACCOUNT_PROVIDERS = {
        name: {"APP": {"client_id": f"fixture-{name}", "secret": "fixture-secret"}}
        for name in ("google", "github")
    }
    started = time()
    monkeypatch.setattr(statekit, "time", SimpleNamespace(time=lambda: started))
    with (
        patch("apps.accounts.oauth_views._auth_budget", return_value=True),
        patch("apps.accounts.oauth_views.SignedGoogleAdapter.get_access_token_data") as google,
        patch("apps.accounts.oauth_views.GitHubOAuth2Adapter.get_access_token_data") as github,
    ):
        begin = client.post(reverse("oauth-start", args=[provider]), {"username": "member"})
        assert begin.status_code == 302
        state = parse_qs(urlsplit(begin.url).query)["state"][0]
        data = {"code": "fixture-code", "state": state}
        callback = reverse(f"{provider}_callback")
        assert Client().get(callback, data).status_code == 400
        assert client.get(reverse(f"{other}_callback"), data).status_code == 400
        assert state in client.session[statekit.STATES_SESSION_KEY]

        started += statekit.STATE_TTL + 1
        assert client.get(callback, data).status_code == 400
        assert state not in client.session[statekit.STATES_SESSION_KEY]
        google.assert_not_called()
        github.assert_not_called()
    assert not User.objects.exists()
    assert not SocialAccount.objects.exists()


@pytest.mark.django_db
def test_last_social_identity_requires_an_alternative_password_login(client):
    RegistrationPolicy.objects.update_or_create(
        pk=1, defaults={"mode": "OPEN", "github_signup_enabled": True},
    )
    user = RegistrationService.register_social(
        identity=VerifiedSocialIdentity("github", "fixture-user", "member@example.test"),
        username="member",
    )
    account = SocialAccount.objects.get(user=user)
    route = reverse("social-connections")
    password = "fixture-password-382!"
    assert not user.has_usable_password()
    client.force_login(user)
    with patch("apps.accounts.oauth_views._auth_budget", return_value=True):
        data = {"account_id": account.pk, "password": password}
        assert client.post(route, data).status_code == 400
        assert SocialAccount.objects.filter(pk=account.pk).exists()
        assert not ChangeLog.objects.filter(actor=user, subject="social_identity_unlinked").exists()
        user.set_password(password)
        user.save(update_fields=["password"])
        client.force_login(user)
        assert client.post(route, {**data, "password": "wrong"}).status_code == 400
        response = client.post(route, data)
        assert response.status_code == 302 and response.url == route
    assert not SocialAccount.objects.filter(pk=account.pk).exists()
    assert ChangeLog.objects.get(actor=user, subject="social_identity_unlinked").old_values == {
        "provider": "github",
    }
    client.logout()
    assert client.login(username=user.username, password=password)


def test_google_adapter_verifies_signed_token_claims(rf):
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    app = SimpleNamespace(client_id="fixture-client")
    adapter = SignedGoogleAdapter(rf.get("/"))
    now = int(time())
    claims = {
        "iss": "https://accounts.google.com", "aud": app.client_id,
        "sub": "fixture-subject", "iat": now, "exp": now + 60,
    }
    with patch(
        "allauth.socialaccount.internal.jwtkit.fetch_key",
        return_value=("RS256", private.public_key()),
    ):
        valid = jwt.encode(claims, private, algorithm="RS256")
        assert adapter._decode_id_token(app, valid)["sub"] == claims["sub"]
        no_expiration = {key: value for key, value in claims.items() if key != "exp"}
        with pytest.raises(OAuth2Error, match="Invalid id_token"):
            adapter._decode_id_token(app, jwt.encode(no_expiration, private, algorithm="RS256"))
        for changes, signing_key in (
            ({"aud": "different-client"}, private),
            ({"iss": "https://invalid.example.test"}, private),
            ({"exp": now - 60}, private),
            ({"exp": str(now + 60)}, private),
            ({}, other),
        ):
            invalid = jwt.encode({**claims, **changes}, signing_key, algorithm="RS256")
            with pytest.raises(OAuth2Error, match="Invalid id_token"):
                adapter._decode_id_token(app, invalid)


@pytest.mark.django_db
@pytest.mark.parametrize("provider", ["google", "github"])
def test_social_identity_obeys_invite_gate_and_existing_login_is_independent(provider, settings):
    settings.INVITATION_CODE_KEYS = {1: "a" * 64}
    settings.INVITATION_EMAIL_KEYS = {1: "b" * 64}
    owner = User.objects.create_superuser("owner", "owner@example.com", "test-password!")
    identity = VerifiedSocialIdentity(provider, "123456", "member@example.com")

    def register(code=None):
        return RegistrationService.register_social(
            identity=identity, username="member", invite_code=code,
        )

    policy, _ = RegistrationPolicy.objects.update_or_create(pk=1, defaults={"mode": "CLOSED"})
    with pytest.raises(RegistrationError, match="REGISTRATION_CLOSED"):
        register()
    policy.mode = "INVITE_ONLY"
    policy.save()
    with pytest.raises(RegistrationError, match="CHANNEL_DISABLED"):
        register()
    setattr(policy, f"{provider}_signup_enabled", True)
    policy.save()
    with pytest.raises(RegistrationError, match="INVITE_REQUIRED"):
        register()
    assert not SocialAccount.objects.exists()
    user = register(issue(actor=owner, bound_email=identity.email))
    assert user.is_active and not user.has_usable_password()
    assert EmailAddress.objects.get(user=user).verified
    assert Redemption.objects.get(user=user).channel == provider.upper()
    policy.mode = "CLOSED"
    policy.save()
    assert find_social_login(identity) == user
    assert find_social_login(VerifiedSocialIdentity(provider, "different", identity.email)) is None


def test_google_callback_requires_oidc_subject_and_boolean_verification():
    account = SocialAccount(provider="google", uid="123", extra_data={
        "sub": "123", "email": " Member@Example.com ", "email_verified": True,
    })
    callback = SocialLogin(account=account)
    assert identity_from_callback(callback) == VerifiedSocialIdentity(
        "google", "123", "member@example.com",
    )
    for claims in ({"email_verified": "true"}, {"sub": "another"}, {"sub": None}):
        original = account.extra_data
        account.extra_data = {**original, **claims}
        with pytest.raises(RegistrationError, match="INVALID_IDENTITY"):
            identity_from_callback(callback)
        account.extra_data = original


@pytest.mark.django_db
@pytest.mark.parametrize("final_mode", ["OPEN", "INVITE_ONLY"])
def test_google_web_callback_checks_nonce_current_policy_and_replay(client, settings, final_mode):
    settings.SOCIALACCOUNT_PROVIDERS = {
        "google": {"APP": {"client_id": "test-client", "secret": "test-secret"}},
    }
    policy, _ = RegistrationPolicy.objects.update_or_create(
        pk=1, defaults={"mode": "OPEN", "google_signup_enabled": True},
    )
    settings.INVITATION_CODE_KEYS = {1: "a" * 64}
    settings.INVITATION_EMAIL_KEYS = {1: "b" * 64}
    owner = User.objects.create_superuser("owner", "owner@example.test", "fixture-password!")
    code = issue(actor=owner, bound_email="member@example.test")
    initial_events = set(OutboxEvent.objects.values_list("pk", flat=True))
    adapter = "apps.accounts.oauth_views.SignedGoogleAdapter"
    callback = reverse("google_callback")
    with (
        patch("apps.accounts.oauth_views._auth_budget", return_value=True),
        patch(f"{adapter}.get_access_token_data", return_value={"access_token": "dummy"}),
        patch(f"{adapter}.complete_login") as exchange,
    ):
        for mismatch, callback_mode, status in (
            (True, "OPEN", 400),
            (False, "INVITE_ONLY", 400),
            (False, "CLOSED", 400),
            (False, final_mode, 302),
        ):
            RegistrationPolicy.objects.filter(pk=policy.pk).update(mode="OPEN")
            form = {"username": "member"}
            if status == 302:
                form["invite_code"] = code
            start = client.post(reverse("oauth-start", args=["google"]), form)
            assert start.status_code == 302
            params = parse_qs(urlsplit(start.url).query)
            if status == 302:
                stashed = client.session[statekit.STATES_SESSION_KEY][params["state"][0]][0]
                assert code not in str(stashed)
                assert code not in start.url
            nonce = params["nonce"][0]
            exchange.return_value = SocialLogin(account=SocialAccount(
                provider="google", uid="fixture-google", extra_data={
                    "sub": "fixture-google", "email": "member@example.test",
                    "email_verified": True, "nonce": nonce + "-wrong" if mismatch else nonce,
                },
            ))
            data = {"code": "fake-code", "state": params["state"][0]}
            RegistrationPolicy.objects.filter(pk=policy.pk).update(mode=callback_mode)
            response = client.get(callback, data)
            assert response.status_code == status
            assert response["Referrer-Policy"] == "no-referrer"
            assert client.get(callback, data).status_code == 400
            if status == 400:
                assert not User.objects.exclude(pk=owner.pk).exists()
                assert not SocialAccount.objects.exists()
                assert not EmailAddress.objects.exists()
                assert not Redemption.objects.exists()
                assert set(OutboxEvent.objects.values_list("pk", flat=True)) == initial_events
                assert "_auth_user_id" not in client.session
    assert exchange.call_count == 4
    member = User.objects.get(username="member")
    assert SocialAccount.objects.get().user_id == member.pk
    assert EmailAddress.objects.get(user=member).verified
    uses = int(final_mode == "INVITE_ONLY")
    assert Invitation.objects.get().uses == uses
    assert Redemption.objects.filter(user=member, channel="GOOGLE").count() == uses


def test_github_callback_requires_stable_id_and_verified_primary_address():
    account = SocialAccount(provider="github", uid="42", extra_data={"id": 42})
    callback = SocialLogin(account=account, email_addresses=[
        EmailAddress(email="backup@example.com", verified=True, primary=False),
        EmailAddress(email="main@example.com", verified=True, primary=True),
    ])
    assert identity_from_callback(callback).email == "main@example.com"
    callback.email_addresses[1].verified = False
    with pytest.raises(RegistrationError, match="INVALID_IDENTITY"):
        identity_from_callback(callback)
    adapter = ClosedSocialAccountAdapter()
    assert not adapter.is_open_for_signup(None, callback)
    with pytest.raises(PermissionDenied):
        adapter.save_user(None, callback)


@pytest.mark.django_db
@pytest.mark.parametrize("mode", ["OPEN", "INVITE_ONLY"])
def test_github_web_flow_requires_state_and_uses_registration_gate(client, settings, mode):
    settings.SOCIALACCOUNT_PROVIDERS = {
        "github": {"APP": {"client_id": "test-client", "secret": "test-secret"}},
    }
    policy, _ = RegistrationPolicy.objects.update_or_create(
        pk=1, defaults={"mode": mode, "github_signup_enabled": True},
    )
    settings.INVITATION_CODE_KEYS = {1: "a" * 64}
    settings.INVITATION_EMAIL_KEYS = {1: "b" * 64}
    operator = User.objects.create_superuser(
        "operator", "operator@example.test", "fixture-operator-password!",
    )
    code = issue(actor=operator, bound_email="member@example.com")
    callback = reverse("github_callback")
    assert client.get(callback, {"code": "fake"}).status_code == 400
    with patch("apps.accounts.oauth_views._auth_budget", return_value=True):
        start = client.post(reverse("oauth-start", args=["github"]), {
            "username": "member", "invite_code": code,
        })
    state = parse_qs(urlsplit(start.url).query)["state"][0]
    data = {"code": "fake", "state": state}
    external = SocialLogin(
        account=SocialAccount(provider="github", uid="42", extra_data={"id": 42}),
        email_addresses=[EmailAddress(email="member@example.com", verified=True, primary=True)],
    )
    prefix = "apps.accounts.oauth_views.GitHubOAuth2Adapter"
    with (
        patch(f"{prefix}.get_access_token_data", return_value={"access_token": "dummy"})
        as token_exchange,
        patch(f"{prefix}.complete_login", return_value=external) as exchange,
    ):
        token_exchange.side_effect = Timeout("fixture network timeout")
        failure = client.get(callback, data)
        assert failure.status_code == 400
        retry_url = reverse("oauth-start", args=["github"])
        assert f'href="{retry_url}"'.encode() in failure.content
        assert state.encode() not in failure.content
        assert client.get(callback, data).status_code == 400
        assert token_exchange.call_count == 1
        exchange.assert_not_called()
        assert "_auth_user_id" not in client.session
        assert not User.objects.filter(username="member").exists()
        assert Invitation.objects.get().uses == 0

        token_exchange.side_effect = None
        with patch("apps.accounts.oauth_views._auth_budget", return_value=True):
            retry = client.post(reverse("oauth-start", args=["github"]), {
                "username": "member", "invite_code": code,
            })
        data["state"] = parse_qs(urlsplit(retry.url).query)["state"][0]
        assert client.get(callback, data).status_code == 302
        assert client.get(callback, data).status_code == 400
        assert exchange.call_count == 1
        client.logout()
        audit = {"actor": operator.username, "reason": "OAuth suspension regression"}
        call_command("set_account_suspension", "member", "suspend", **audit)
        with patch("apps.accounts.oauth_views._auth_budget", return_value=True):
            start = client.post(reverse("oauth-start", args=["github"]), {"username": "newname"})
        suspended_state = parse_qs(urlsplit(start.url).query)["state"][0]
        with patch.object(RegistrationService, "register_social") as signup:
            assert client.get(callback, {**data, "state": suspended_state}).status_code == 400
        signup.assert_not_called()
        assert "_auth_user_id" not in client.session
        assert not User.objects.filter(username="newname").exists()
        call_command("set_account_suspension", "member", "restore", **audit)
        policy.mode = "CLOSED"
        policy.save()
        with patch("apps.accounts.oauth_views._auth_budget", return_value=True):
            start = client.post(reverse("oauth-start", args=["github"]))
        state = parse_qs(urlsplit(start.url).query)["state"][0]
        assert client.get(callback, {**data, "state": state}).status_code == 302
    assert SocialAccount.objects.count() == 1
    assert Invitation.objects.get().uses == int(mode == "INVITE_ONLY")
    assert Redemption.objects.filter(user__username="member", channel="GITHUB").count() == int(
        mode == "INVITE_ONLY",
    )


@pytest.mark.django_db
def test_password_reauthenticated_connection_works_with_closed_registration(client, settings):
    settings.SOCIALACCOUNT_PROVIDERS = {
        "github": {"APP": {"client_id": "test-client", "secret": "test-secret"}},
    }
    user = User.objects.create_superuser("member", "member@example.com", "test-password!")
    RegistrationPolicy.objects.update_or_create(pk=1, defaults={"mode": "CLOSED"})
    client.force_login(user)
    begin = reverse("oauth-connect", args=["github"])
    with patch("apps.accounts.oauth_views._auth_budget", return_value=True):
        assert client.post(begin, {"password": "wrong"}).status_code == 400
        start = client.post(begin, {"password": "test-password!"})
    state = parse_qs(urlsplit(start.url).query)["state"][0]
    external = SocialLogin(
        account=SocialAccount(provider="github", uid="84", extra_data={"id": 84}),
        email_addresses=[EmailAddress(email="external@example.com", verified=True, primary=True)],
    )
    prefix = "apps.accounts.oauth_views.GitHubOAuth2Adapter"
    with (
        patch(f"{prefix}.get_access_token_data", return_value={"access_token": "dummy"}),
        patch(f"{prefix}.complete_login", return_value=external),
    ):
        assert client.get(reverse("github_callback"), {"state": state, "code": "fake"}).url == (
            reverse("social-connections")
        )
    account = SocialAccount.objects.get(user=user)
    assert User.objects.count() == 1
    with patch("apps.accounts.oauth_views._auth_budget", return_value=True):
        data = {"account_id": account.pk, "password": "test-password!"}
        assert client.post(reverse("social-connections"), data).status_code == 400
        EmailAddress.objects.create(user=user, email=user.email, verified=True, primary=True)
        assert client.post(reverse("social-connections"), data).status_code == 302
    assert not SocialAccount.objects.exists()
