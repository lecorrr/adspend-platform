"""`adspend-web relay_alerts`: delivers the alert notices, to n8n, which posts them to
Telegram, or straight to Telegram where the app is set up so.

It runs beside the app where n8n does, on this machine, as the notifier service of the compose
file: a round every few seconds until it is stopped. `--once` delivers what is due and stops,
for a test or a cron line; it fails when a notice could not be delivered. On Cloud Run the daily
run asks the app to deliver instead, through the API.
"""

import signal
import threading
from argparse import ArgumentParser
from collections.abc import Callable
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections
from django.utils import timezone

from adspend.web.config import AlertChannel, N8nAlerts
from adspend.web.pacing import relay


class Command(BaseCommand):
    help = "Deliver the alert notices: every few seconds until stopped, or once."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            "--once", action="store_true", help="deliver what is due now, then stop"
        )
        parser.add_argument(
            "--every", type=float, default=15.0, help="seconds between rounds (default: 15)"
        )

    def handle(self, *args: Any, **options: Any) -> None:
        configured: AlertChannel | None = settings.ADSPEND_ALERTS
        if configured is None:
            raise CommandError(
                "alerts are not sent from here: set ADSPEND_WEB_ALERTS_URL and "
                "ADSPEND_WEB_ALERTS_SECRET for n8n, or ADSPEND_WEB_ALERTS_TELEGRAM_TOKEN and "
                "ADSPEND_WEB_ALERTS_TELEGRAM_CHAT for Telegram"
            )
        every: float = options["every"]
        if every <= 0:
            raise CommandError("--every is a number of seconds above 0")
        if options["once"]:
            if self._round(configured, lambda: True).failed:
                raise CommandError("some alert notices were not delivered; see above")
            return
        # A SIGTERM from Docker lets the notice in hand finish, then stops.
        stopping = threading.Event()
        before = {stop: signal.getsignal(stop) for stop in (signal.SIGTERM, signal.SIGINT)}
        for stop in before:
            signal.signal(stop, lambda number, frame: stopping.set())
        where = (
            configured.url
            if isinstance(configured, N8nAlerts)
            else f"Telegram chat {configured.chat}"
        )
        self.stdout.write(f"relaying alert notices to {where} every {every:g} s")
        try:
            while True:
                self._round(configured, lambda: not stopping.is_set())
                if stopping.wait(every):
                    self.stdout.write("stopped")
                    return
        finally:
            for stop, handler in before.items():
                signal.signal(stop, handler)

    def _round(self, configured: AlertChannel, keep_going: Callable[[], bool]) -> relay.Relayed:
        close_old_connections()
        with relay.http_client() as http:
            relayed = relay.relay(configured, http, timezone.now, keep_going)
        if relayed.tried:
            self.stdout.write(
                f"alert notices: {relayed.sent} sent, {relayed.waiting} to try again, "
                f"{relayed.given_up} given up"
            )
        return relayed
