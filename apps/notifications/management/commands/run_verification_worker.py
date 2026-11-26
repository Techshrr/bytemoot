from time import sleep
from urllib.parse import urlsplit

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections

from apps.notifications.worker import process_next_registration


class Command(BaseCommand):
    help = "Deliver confirmation mail for queued email registrations."

    def add_arguments(self, parser):
        parser.add_argument("--origin", required=True, help="Public HTTPS site origin.")
        parser.add_argument("--once", action="store_true", help="Drain due jobs and exit.")

    def handle(self, *args, **options):
        origin = options["origin"].rstrip("/")
        try:
            url = urlsplit(origin)
            port = url.port
        except ValueError:
            raise CommandError("Invalid public HTTPS origin.") from None
        if (
            url.scheme != "https" or not url.hostname or url.username is not None
            or url.path or url.query or url.fragment
            or port == 0 or "\\" in origin or any(char.isspace() for char in origin)
        ):
            raise CommandError("Supply a public HTTPS origin without credentials or a path.")
        if not settings.EMAIL_BACKEND.endswith(".smtp.EmailBackend"):
            raise CommandError("Configure an SMTP backend before starting the worker.")
        if not settings.EMAIL_TIMEOUT or not 0 < settings.EMAIL_TIMEOUT <= 60:
            raise CommandError("Configure an SMTP timeout of 1 to 60 seconds.")
        try:
            while True:
                close_old_connections()
                if not process_next_registration(origin):
                    if options["once"]:
                        return
                    sleep(2)
        except KeyboardInterrupt:
            return
