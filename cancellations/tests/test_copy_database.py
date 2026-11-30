"""copy_database: move all data into another empty database and prove it arrived."""

import io
import os
import tempfile

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connections
from django.test import TestCase

from cancellations.management.commands.copy_database import ALIAS
from cancellations.models import CancellationCase, CaseEvent, MailboxState
from cancellations.services.inbound import ingest

from .factories import inbound, make_sent_case, make_user


class CopyDatabaseTests(TestCase):
    def setUp(self):
        # The command opens its own connection to the target; allow that alias in these tests.
        allowed = type(self).databases
        type(self).databases = set(allowed) | {ALIAS}
        self.addCleanup(setattr, type(self), "databases", allowed)
        fd, self.path = tempfile.mkstemp(suffix=".sqlite3")
        os.close(fd)
        os.remove(self.path)  # a brand-new, empty database file
        self.url = "sqlite:///" + self.path.replace("\\", "/")
        self.addCleanup(lambda: os.path.exists(self.path) and os.remove(self.path))
        user = make_user()
        self.case = make_sent_case(user)
        ingest(inbound(subject=f"Re: {self.case.reference}"))
        MailboxState.objects.create(folder="INBOX", last_uid=13)

    def run_command(self, *args):
        out = io.StringIO()
        call_command("copy_database", "--to", self.url, *args, stdout=out)
        return out.getvalue()

    def target_counts(self):
        import sqlite3

        db = sqlite3.connect(self.path)
        try:
            return {t: db.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
                    for t in ("cancellations_cancellationcase", "cancellations_caseevent", "cancellations_casedocument",
                              "cancellations_caseemail", "cancellations_mailboxstate", "auth_user", "auth_user_groups",
                              "auth_group")}
        finally:
            db.close()

    def test_copies_everything_and_verifies(self):
        out = self.run_command()
        self.assertIn("records match", out)
        counts = self.target_counts()
        self.assertEqual(counts["cancellations_cancellationcase"], CancellationCase.objects.count())
        self.assertEqual(counts["cancellations_caseevent"], CaseEvent.objects.count())
        self.assertEqual(counts["cancellations_mailboxstate"], 1)
        self.assertEqual((counts["auth_user"], counts["auth_user_groups"], counts["auth_group"]), (1, 1, 1))
        self.assertNotIn(ALIAS, connections.settings)  # cleaned up

    def test_refuses_a_target_with_data_and_check_only_compares(self):
        self.run_command()
        with self.assertRaisesRegex(CommandError, "already has data"):
            self.run_command()
        self.assertIn("records match", self.run_command("--check"))

    def test_check_reports_a_difference(self):
        self.run_command()
        MailboxState.objects.create(folder="Other")  # source changed after the copy
        with self.assertRaisesRegex(CommandError, "Do NOT switch"):
            self.run_command("--check")

    def test_refuses_the_same_database(self):
        from cancellations.management.commands.copy_database import same_database

        a = {"HOST": "db-cluster.ondigitalocean.com", "PORT": 25060, "NAME": "defaultdb"}
        self.assertTrue(same_database(a, {"HOST": "DB-cluster.ondigitalocean.com", "PORT": "25060", "NAME": "defaultdb"}))
        self.assertFalse(same_database(a, {**a, "NAME": "imoth_cancellations"}))

    def test_bad_url(self):
        with self.assertRaisesRegex(CommandError, "could not be read|Could not connect"):
            call_command("copy_database", "--to", "nonsense://x", stdout=io.StringIO())
