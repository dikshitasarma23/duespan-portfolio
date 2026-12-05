import logging
import os
from pathlib import Path
from time import monotonic, sleep

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, close_old_connections

from settlement.worker import POLL_SECONDS, run_once
from settlement.reconciliation import service_scopes

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Process leased synthetic disbursements from the application queue."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Process at most one due item.")

    def handle(self, *args, **options):
        if "rail" not in settings.DATABASES or settings.DATABASES["default"]["USER"] != "duespan_worker":
            raise CommandError("Use the dedicated worker and simulator database credentials.")
        heartbeat_file = os.environ.get("DUESPAN_WORKER_HEARTBEAT")
        heartbeat = Path(heartbeat_file) if heartbeat_file else None
        next_scan = monotonic() + POLL_SECONDS
        while True:
            close_old_connections()
            try:
                processed = run_once()
            except DatabaseError:
                if options["once"]:
                    raise
                logger.exception("settlement_app_transaction_failed")
                processed = False
            else:
                if heartbeat is not None:
                    heartbeat.touch()
            if options["once"]:
                return
            if not processed:
                if monotonic() >= next_scan:
                    service_scopes()
                    next_scan = monotonic() + 30
                sleep(POLL_SECONDS)
