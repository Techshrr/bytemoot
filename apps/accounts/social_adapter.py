"""Guard allauth's default writes and translate verified callback data."""

import re

from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from allauth.socialaccount.models import SocialApp
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import validate_email
from django.views.decorators.debug import sensitive_variables

from apps.siteconfig.runtime import effective_oauth_providers, inflight_oauth_provider_config

from .models import User
from .services import RegistrationError, VerifiedSocialIdentity


@sensitive_variables()
def identity_from_callback(sociallogin):
    """Accept a SocialLogin only after the provider adapter has verified its response."""
    account = sociallogin.account
    data = account.extra_data
    if account.provider == "google":
        subject = data.get("sub")
        email = data.get("email") if data.get("email_verified") is True else None
    elif account.provider == "github":
        uid = data.get("id")
        subject = str(uid) if type(uid) is int and uid > 0 else None
        addresses = [
            address.email
            for address in sociallogin.email_addresses
            if address.primary is True and address.verified is True
        ]
        email = addresses[0] if len(addresses) == 1 else None
    else:
        raise RegistrationError("INVALID_IDENTITY")
    if (
        not isinstance(subject, str)
        or subject != account.uid
        or not re.fullmatch(r"[!-~]{1,191}", subject)
        or not isinstance(email, str)
    ):
        raise RegistrationError("INVALID_IDENTITY")
    try:
        email = User.objects.normalize_email(email)
        if len(email) > 254:
            raise ValidationError("Email too long.")
        validate_email(email)
    except ValidationError:
        raise RegistrationError("INVALID_IDENTITY") from None
    return VerifiedSocialIdentity(account.provider, subject, email)


class ClosedSocialAccountAdapter(DefaultSocialAccountAdapter):
    """Keep upstream automatic writes disabled until routed callbacks are enabled."""

    def list_apps(self, request, provider=None, client_id=None):
        providers = dict(effective_oauth_providers())
        is_callback = bool(
            request is not None and "/callback/" in (getattr(request, "path", "") or "")
        )
        if is_callback:
            for cand in (provider,) if provider else ("google", "github"):
                if cand not in providers:
                    inflight = inflight_oauth_provider_config(cand)
                    if inflight is not None:
                        providers[cand] = inflight
        apps = []
        for prov_id, cfg in providers.items():
            if provider and prov_id != provider:
                continue
            app_cfg = cfg.get("APP") or {}
            cid = app_cfg.get("client_id", "")
            if client_id and cid != client_id:
                continue
            apps.append(
                SocialApp(
                    provider=prov_id,
                    provider_id=prov_id,
                    name=prov_id,
                    client_id=cid,
                    secret=app_cfg.get("secret", ""),
                    key=app_cfg.get("key", ""),
                    settings=cfg,
                )
            )
        if apps:
            return apps
        return super().list_apps(request, provider=provider, client_id=client_id)

    def is_open_for_signup(self, request, sociallogin):
        return False

    def save_user(self, request, sociallogin, form=None):
        raise PermissionDenied("Use RegistrationService.")
