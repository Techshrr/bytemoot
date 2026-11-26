from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError


def test_callback_check_prints_https_urls_without_credentials(settings):
    settings.ALLOWED_HOSTS = ["forum.example.test"]
    settings.SOCIALACCOUNT_PROVIDERS = {
        provider: {"APP": {"client_id": "fixture-client", "secret": "fixture-secret"}}
        for provider in ("google", "github")
    }
    output = StringIO()
    call_command(
        "check_oauth_callbacks", "https://forum.example.test:8443/", "google", "github",
        "google", stdout=output,
    )
    assert output.getvalue().splitlines() == [
        "https://forum.example.test:8443/accounts/google/login/callback/",
        "https://forum.example.test:8443/accounts/github/login/callback/",
    ]


@pytest.mark.parametrize("origin", [
    "http://forum.example.test",
    "https://forum.example.test:",
    "https://user@forum.example.test",
    "https://forum.example.test/accounts/",
    "https://forum.example.test/#fragment",
    "https://other.example.test",
])
def test_callback_check_rejects_invalid_or_unconfigured_origin(origin, settings):
    settings.ALLOWED_HOSTS = ["forum.example.test"]
    settings.SOCIALACCOUNT_PROVIDERS = {
        "google": {"APP": {"client_id": "fixture-client", "secret": "fixture-secret"}},
    }
    output = StringIO()
    with pytest.raises(CommandError, match="HTTPS origin|DJANGO_ALLOWED_HOSTS"):
        call_command("check_oauth_callbacks", origin, "google", stdout=output)
    assert not output.getvalue()


def test_callback_check_rejects_partial_provider_configuration(settings):
    settings.ALLOWED_HOSTS = ["forum.example.test"]
    settings.SOCIALACCOUNT_PROVIDERS = {
        "google": {"APP": {"client_id": "fixture-client", "secret": "fixture-secret"}},
        "github": {"APP": {"client_id": "fixture-client"}},
    }
    output = StringIO()
    with pytest.raises(CommandError, match="github OAuth credentials"):
        call_command(
            "check_oauth_callbacks", "https://forum.example.test", "google", "github",
            stdout=output,
        )
    assert not output.getvalue()
