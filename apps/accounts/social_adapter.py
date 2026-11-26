"""Guard allauth's default writes and translate verified callback data."""

import re

from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import validate_email
from django.views.decorators.debug import sensitive_variables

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

    def is_open_for_signup(self, request, sociallogin):
        return False

    def save_user(self, request, sociallogin, form=None):
        raise PermissionDenied("Use RegistrationService.")
