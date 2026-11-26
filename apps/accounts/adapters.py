from allauth.account.adapter import DefaultAccountAdapter
from django.core.exceptions import PermissionDenied


class ClosedAccountAdapter(DefaultAccountAdapter):
    """Do not let allauth defaults create users before the HTTP integration is reviewed."""

    def is_open_for_signup(self, request):
        return False

    def save_user(self, request, user, form, commit=True):
        raise PermissionDenied("Use the registration service.")
