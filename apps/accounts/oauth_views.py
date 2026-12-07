import secrets
from base64 import urlsafe_b64encode

from allauth.socialaccount.adapter import get_adapter
from allauth.socialaccount.internal import statekit
from allauth.socialaccount.models import SocialAccount
from allauth.socialaccount.providers.github.views import GitHubOAuth2Adapter
from allauth.socialaccount.providers.google.views import GoogleOAuth2Adapter, _verify_and_decode
from allauth.socialaccount.providers.oauth2.client import OAuth2Error
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings
from django.contrib.auth import login, update_session_auth_hash
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods, require_safe
from redis.exceptions import RedisError
from requests import RequestException

from common.client_address import client_address
from common.rate_limit import auth_budget as _auth_budget

from apps.siteconfig.runtime import effective_oauth_providers
from apps.siteconfig.secrets import get_secret_raw_for_integration

from .models import SecurityEvent
from .security_events import record_security_event
from .services import RegistrationError, RegistrationService, find_social_login
from .social_adapter import identity_from_callback
from .social_links import link_identity, unlink_identity


class SignedGoogleAdapter(GoogleOAuth2Adapter):
    def _decode_id_token(self, app, id_token):
        claims = _verify_and_decode(app, id_token, verify_signature=True)
        if type(claims.get("exp")) is not int:
            raise OAuth2Error("Invalid id_token")
        return claims


ADAPTERS = {"google": SignedGoogleAdapter, "github": GitHubOAuth2Adapter}


def _invite_cipher():
    return MultiFernet([
        Fernet(urlsafe_b64encode(
            salted_hmac("bytemoot.oauth.invite.v1", "", secret=secret, algorithm="sha256").digest()
        ))
        for secret in (settings.SECRET_KEY, *settings.SECRET_KEY_FALLBACKS)
    ])


@sensitive_variables()
def _open_invite(value):
    if not value:
        return None
    try:
        return _invite_cipher().decrypt(value.encode("ascii")).decode("utf-8")
    except InvalidToken:
        raise RegistrationError("INVALID_INVITE_STATE") from None


def _configured(provider, *, allow_inflight=False):
    if provider not in ADAPTERS:
        raise Http404()
    if provider in effective_oauth_providers():
        return
    if allow_inflight:
        secret_val = get_secret_raw_for_integration(f"{provider.upper()}_OAUTH_CLIENT_SECRET")
        if secret_val and provider in (getattr(settings, "SOCIALACCOUNT_PROVIDERS", {}) or {}):
            return
    raise Http404()


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@sensitive_post_parameters("invite_code", "password")
@csrf_protect
@sensitive_variables()
def start(request, provider, connect=False):
    _configured(provider)
    if connect and not request.user.is_authenticated:
        return redirect("login")
    if not connect and request.user.is_authenticated:
        return redirect("home")
    if request.method == "POST":
        try:
            allowed = _auth_budget(request, "oauth-start")
        except RedisError:
            return _failure(request, provider, status=503)
        if not allowed:
            return _failure(request, provider, status=429)
        binding = None
        if connect:
            password = request.POST.get("password", "")
            if not 0 < len(password) <= 256 or not request.user.check_password(password):
                return _failure(request, provider)
            binding = {
                "user_id": request.user.pk,
                "auth_hash": request.user.get_session_auth_hash(),
            }
        username = request.POST.get("username", "").strip()
        invite = request.POST.get("invite_code", "").strip()
        if len(username) > 24 or len(invite) > 49:
            return _failure(request, provider)
        nonce = secrets.token_urlsafe(32)
        oauth = get_adapter().get_provider(request, provider)
        params = {"nonce": nonce} if provider == "google" else {}
        sealed_invite = _invite_cipher().encrypt(invite.encode()).decode() if invite else ""
        return oauth.redirect(
            request,
            "login",
            data={
                "bytemoot": True,
                "username": username,
                "sealed_invite": sealed_invite,
                "nonce": nonce,
                "binding": binding,
            },
            auth_params=params,
        )
    return render(request, "web/oauth.html", {"provider": provider, "connect": connect})


@require_safe
@never_cache
@sensitive_variables()
def callback(request, provider):
    _configured(provider, allow_inflight=True)
    try:
        if not _auth_budget(request, "oauth-callback", limit=20):
            return _failure(request, provider, status=429)
    except RedisError:
        return _failure(request, provider, status=503)
    state_id = request.GET.get("state", "")
    state = statekit.unstash_state(request, provider_id=provider, state_id=state_id)
    data = state.get("data") if state else None
    code = request.GET.get("code")
    if (
        request.method != "GET"
        or not isinstance(data, dict)
        or data.get("bytemoot") is not True
        or not code
        or "error" in request.GET
    ):
        return _failure(request, provider)
    binding = data.get("binding")
    if binding is None:
        if request.user.is_authenticated:
            return _failure(request, provider)
    elif (
        not request.user.is_authenticated
        or request.user.pk != binding.get("user_id")
        or not constant_time_compare(request.user.get_session_auth_hash(), binding["auth_hash"])
    ):
        return _failure(request, provider)
    adapter = ADAPTERS[provider](request)
    app = adapter.get_provider().app
    addr = client_address(request)
    try:
        client = adapter.get_client(request, app)
        response = adapter.get_access_token_data(
            request,
            app,
            client,
            pkce_code_verifier=state.get("pkce_code_verifier"),
        )
        external = adapter.complete_login(
            request, app, adapter.parse_token(response), response=response
        )
        if provider == "google":
            nonce = external.account.extra_data.get("nonce")
            if not isinstance(nonce, str) or not constant_time_compare(nonce, data["nonce"]):
                raise RegistrationError("INVALID_IDENTITY")
        identity = identity_from_callback(external)
        if binding is not None:
            link_identity(
                user_id=request.user.pk,
                identity=identity,
                auth_hash=binding["auth_hash"],
                address=addr,
            )
            result = redirect("social-connections")
            result["Referrer-Policy"] = "no-referrer"
            return result
        user = find_social_login(identity)
        if user is None:
            user = RegistrationService.register_social(
                identity=identity,
                username=data["username"],
                invite_code=_open_invite(data["sealed_invite"]),
            )
    except RedisError:
        return _failure(request, provider, status=503)
    except RegistrationError as exc:
        return _failure(request, provider, conflict=(exc.code == "IDENTITY_CONFLICT"))
    except (
        OAuth2Error,
        RequestException,
        ValidationError,
        PermissionDenied,
        ValueError,
        KeyError,
        TypeError,
    ):
        return _failure(request, provider)
    record_security_event(
        user.pk, SecurityEvent.Kind.LOGIN_SUCCEEDED, address=addr,
    )
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    response = redirect("home")
    response["Referrer-Policy"] = "no-referrer"
    return response


@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
@sensitive_post_parameters("password")
@csrf_protect
def connections(request):
    if not request.user.is_authenticated:
        return redirect("login")
    status, message = 200, None
    if request.method == "POST":
        try:
            allowed = _auth_budget(request, "oauth-disconnect")
        except RedisError:
            allowed, status = False, 503
        if not allowed:
            status = 429 if status == 200 else status
            message = "暂时无法提交，请稍后再试。"
        else:
            value = request.POST.get("account_id", "")
            password = request.POST.get("password", "")
            try:
                if not value.isascii() or not value.isdecimal() or len(value) > 19:
                    raise ValidationError("Invalid account.")
                account_id = int(value)
                if not 0 < account_id < 2**63 or not 0 < len(password) <= 256:
                    raise ValidationError("Invalid input.")
                updated_user = unlink_identity(
                    user_id=request.user.pk,
                    account_id=account_id,
                    password=password,
                    address=client_address(request),
                )
            except (ValidationError, PermissionDenied):
                status, message = 400, "解绑失败，请确认当前密码和已验证邮箱。"
            else:
                update_session_auth_hash(request, updated_user)
                return redirect("social-connections")
    response = render(
        request,
        "web/social_connections.html",
        {
            "accounts": SocialAccount.objects.filter(user=request.user).order_by("provider", "pk"),
            "providers": effective_oauth_providers(),
            "message": message,
            "has_password": request.user.has_usable_password(),
        },
        status=status,
    )
    if status == 429:
        response["Retry-After"] = "60"
    return response


def _failure(request, provider, status=400, *, conflict=False):
    retry_route = "oauth-connect" if request.user.is_authenticated else "oauth-start"
    response = render(
        request,
        "web/oauth.html",
        {
            "failed": True,
            "conflict": conflict,
            "unavailable": status == 503,
            "retry_url": reverse(retry_route, args=[provider]),
        },
        status=status,
    )
    response["Referrer-Policy"] = "no-referrer"
    if status == 429:
        response["Retry-After"] = "60"
    return response
