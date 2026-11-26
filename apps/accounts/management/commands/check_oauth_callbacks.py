from urllib.parse import urlsplit

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.http.request import validate_host
from django.urls import reverse


class Command(BaseCommand):
    help = "Check OAuth configuration and print HTTPS callback URLs without contacting providers."

    def add_arguments(self, parser):
        parser.add_argument("origin", help="Public HTTPS origin for the deployment.")
        parser.add_argument("providers", nargs="+", choices=("google", "github"))

    def handle(self, *args, **options):
        origin = options["origin"].removesuffix("/")
        try:
            parsed = urlsplit(origin)
            port = parsed.port
        except ValueError:
            raise CommandError("Provide a valid HTTPS origin.") from None
        if (
            parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.path or port == 0 or parsed.netloc.endswith(":")
            or any(char.isspace() for char in origin)
            or any(char in origin for char in "?#\\")
        ):
            raise CommandError("Provide a valid HTTPS origin.")
        host = parsed.hostname
        if ":" in host:
            host = f"[{host}]"
        if not validate_host(host, settings.ALLOWED_HOSTS):
            raise CommandError("The callback hostname is absent from DJANGO_ALLOWED_HOSTS.")
        providers = dict.fromkeys(options["providers"])
        for provider in providers:
            app = settings.SOCIALACCOUNT_PROVIDERS.get(provider, {}).get("APP", {})
            if not app.get("client_id") or not app.get("secret"):
                raise CommandError(f"{provider} OAuth credentials are not configured.")
        for provider in providers:
            self.stdout.write(origin + reverse(f"{provider}_callback"))
