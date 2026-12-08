import time

from django.core.management.base import BaseCommand

from apps.notifications.services import process_due_deliveries


class Command(BaseCommand):
    help = "Send pending notification emails and retry failed ones whose back-off has elapsed."

    def add_arguments(self, parser):
        parser.add_argument("--loop", action="store_true", help="Run continuously (worker mode).")
        parser.add_argument("--interval", type=int, default=30, help="Seconds between runs in --loop mode.")
        parser.add_argument("--limit", type=int, default=100)

    def handle(self, *args, **opts):
        while True:
            stats = process_due_deliveries(limit=opts["limit"])
            self.stdout.write(f"processed={stats['processed']} sent={stats['sent']} failed={stats['failed']}")
            if not opts["loop"]:
                break
            time.sleep(opts["interval"])
