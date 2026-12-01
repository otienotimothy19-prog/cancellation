import logging
import time

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import close_old_connections

from cancellations.services import portal
from cancellations.services.mailbox import poll
from cancellations.services.sla import check_sla

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = ("Background worker: poll the mailbox every MAIL_POLL_INTERVAL s, run SLA checks every SLA_CHECK_INTERVAL s "
            "and check confirmed cases against the Production Portal every PORTAL_CHECK_INTERVAL s.")

    def handle(self, **options):
        self.stdout.write("Worker started")
        last = {"sla": 0.0, "portal": 0.0}
        while True:
            close_old_connections()
            self.run_once(last)
            time.sleep(settings.MAIL_POLL_INTERVAL)

    def run_once(self, last, now=None):
        """One pass. Each job has its own error handling, so one failing job (say, the mail server
        refusing a reminder) never stops the others, and a failing job waits for its own interval."""
        now = time.monotonic() if now is None else now
        if settings.EMAIL_PROVIDER == "zoho":
            self._job("Mailbox poll", self._poll)
        if now - last["sla"] >= settings.SLA_CHECK_INTERVAL:
            last["sla"] = now
            self._job("SLA check", self._sla)
        if portal.enabled() and now - last["portal"] >= settings.PORTAL_CHECK_INTERVAL:
            last["portal"] = now
            self._job("Production Portal check", self._portal)

    @staticmethod
    def _job(name, fn):
        try:
            fn()
        except Exception:
            logger.exception("%s failed; trying again next time", name)

    @staticmethod
    def _poll():
        r = poll()
        if r.fetched or r.error:
            logger.info("Mailbox: fetched=%s new=%s error=%s", r.fetched, r.created, r.error or "-")

    @staticmethod
    def _sla():
        s = check_sla()
        if s.reminded or s.flagged_stale:
            logger.info("SLA: reminded=%s stale=%s", s.reminded, s.flagged_stale)

    @staticmethod
    def _portal():
        c = portal.check_due()
        if c:
            logger.info("Production Portal check: %s", c)
