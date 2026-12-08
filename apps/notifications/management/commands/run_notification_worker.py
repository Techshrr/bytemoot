from time import sleep

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from apps.lotteries.services import draw_due_lotteries
from apps.notifications.inbox import process_next_reply


class Command(BaseCommand):
    help = "Generate inbox notifications from queued replies and auto-draw due lotteries."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Drain due reply events and exit.")

    def handle(self, *args, **options):
        try:
            while True:
                close_old_connections()
                if not process_next_reply():
                    draw_due_lotteries()
                    if options["once"]:
                        return
                    sleep(2)
        except KeyboardInterrupt:
            return
