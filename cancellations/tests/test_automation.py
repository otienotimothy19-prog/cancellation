"""Automation: clear, verified confirmations close themselves (with Undo); late insurers are chased once."""

from datetime import timedelta

from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from cancellations.models import CancellationCase, CaseEmail, Cover
from cancellations.services.automation import undo_auto_confirm
from cancellations.services.inbound import ingest
from cancellations.services.sla import check_sla
from cancellations.services.workflow import S, TransitionError

from .factories import inbound, make_sent_case, make_user

C = CaseEmail.Classification
QUOTE = "\n\nOn Mon, 1 Dec 2026 at 10:00, IMOTH Cancellations <cancellation@imoth.co.ke> wrote:\n> Please cancel the following cover\n"


@override_settings(AUTO_CONFIRM_REPLIES=True)
class AutoConfirmTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.case = make_sent_case(self.user)

    def reply(self, text="Done. Kind regards", n=1, **kw):
        kw.setdefault("subject", f"Re: {self.case.reference}")
        email, _ = ingest(inbound(text=text + QUOTE, message_id=f"<r{n}@insurer.test>", **kw))
        self.case.refresh_from_db()
        return email

    def test_clear_verified_reply_confirms_and_closes(self):
        email = self.reply("The policy has been cancelled as requested.")
        self.assertEqual(self.case.status, S.CLOSED)
        self.assertIsNotNone(self.case.auto_confirmed_at)
        self.assertEqual(self.case.confirmed_effective_date, self.case.effective_date)
        self.assertEqual(self.case.cover.status, Cover.Status.CANCELLED)
        email.refresh_from_db()
        self.assertEqual((email.classification, email.reviewed_by), (C.CONFIRMATION, None))
        event = self.case.events.get(action="AUTO_CONFIRMED")
        self.assertIn("The policy has been cancelled as requested", event.note)

    def test_unclear_or_negative_replies_wait_for_a_person(self):
        for n, text in enumerate(["Not yet done, will revert", "Kindly provide the signed form", "Is the vehicle sold?",
                                  "We are unable to cancel this policy", "Received, we will revert.",
                                  "This will be cancelled once we receive payment"], start=10):
            with self.subTest(text=text):
                email = self.reply(text, n=n)
                self.assertEqual(self.case.status, S.SENT)
                self.assertEqual(CaseEmail.objects.get(pk=email.pk).classification, C.UNREVIEWED)

    def test_unverified_sender_never_confirms(self):
        email = self.reply("Done", from_address="someone@elsewhere.test", from_email="someone@elsewhere.test")
        self.assertIsNone(email.case)  # held in the Unmatched inbox as before
        self.assertEqual(self.case.status, S.SENT)
        self.reply("Done", n=2, headers={})  # known address but SPF/DMARC not passed
        self.assertEqual(self.case.status, S.SENT)

    def test_matched_only_by_a_number_in_the_text_never_confirms(self):
        self.reply(f"Done for {self.case.cover.policy_number}", subject="Re: your email")
        self.assertEqual(self.case.status, S.SENT)
        self.assertTrue(CaseEmail.objects.filter(case=self.case, matched_by=CaseEmail.MatchedBy.POLICY_NUMBER).exists())

    def test_switched_off(self):
        with self.settings(AUTO_CONFIRM_REPLIES=False):
            self.reply("Done")
        self.assertEqual(self.case.status, S.SENT)

    def test_undo_puts_everything_back(self):
        email = self.reply("Done")
        self.client.force_login(self.user)
        page = self.client.get(self.case.get_absolute_url())
        self.assertContains(page, "Confirmed automatically")
        self.assertContains(self.client.get(reverse("cancellations:dashboard")), "Confirmed automatically")
        r = self.client.post(reverse("cancellations:case_undo_auto_confirm", args=[self.case.pk]), follow=True)
        self.assertContains(r, "Automatic confirmation undone")
        self.case.refresh_from_db()
        self.assertEqual((self.case.status, self.case.confirmed_at, self.case.refund_amount, self.case.auto_confirmed_at),
                         (S.SENT, None, None, None))
        self.assertEqual(self.case.cover.status, Cover.Status.ACTIVE)
        email.refresh_from_db()
        self.assertEqual(email.classification, C.UNREVIEWED)
        self.assertTrue(self.case.events.filter(action="AUTO_CONFIRM_UNDONE", actor=self.user).exists())
        self.assertContains(r, "Record decision")  # a person decides now

    def test_undo_only_for_automatic_and_only_in_time(self):
        from cancellations.services.workflow import review_inbound_email

        manual = self.reply("Done", n=5)
        CancellationCase.objects.filter(pk=self.case.pk).update(auto_confirmed_at=timezone.now() - timedelta(days=8))
        with self.assertRaises(TransitionError):  # too late
            undo_auto_confirm(self.case, self.user)
        other = make_sent_case(self.user)
        reply, _ = ingest(inbound(subject=f"Re: {other.reference}", text="maybe", message_id="<m@insurer.test>"))
        review_inbound_email(reply, C.CONFIRMATION, self.user, confirmed_effective_date=other.effective_date)
        with self.assertRaises(TransitionError):  # confirmed by a person: nothing to undo
            undo_auto_confirm(other, self.user)
        self.assertIsNotNone(manual)


@override_settings(CHASE_INSURER=True, SLA_ALERT_EMAIL="team@imoth.test")
class ChaseInsurerTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.user.email = "staff@imoth.test"
        self.user.save()
        self.case = make_sent_case(self.user)
        mail.outbox.clear()
        self.later = self.case.last_sent_at + timedelta(hours=self.case.cover.insurer.sla_hours + 1)

    def test_insurer_reminded_once_on_the_thread(self):
        result = check_sla(now=self.later)
        self.assertEqual(result.chased, [self.case.reference])
        chase = next(m for m in mail.outbox if self.case.cover.insurer.cancellation_email in m.to)
        self.assertIn(self.case.reference, chase.subject)
        self.assertTrue(chase.subject.startswith("Reminder:"))
        request = self.case.emails.get(classification=C.REQUEST)
        self.assertEqual(chase.extra_headers["In-Reply-To"], request.message_id)
        self.assertEqual(chase.reply_to, [self.case.reply_to_address])
        self.assertTrue(any("staff@imoth.test" in m.to for m in mail.outbox))  # staff still told
        self.assertTrue(self.case.emails.filter(classification=C.CHASE).exists())
        self.assertTrue(self.case.events.filter(action="INSURER_CHASED").exists())
        count = len(mail.outbox)
        self.assertEqual(check_sla(now=self.later + timedelta(hours=2)).chased, [])  # once only
        self.assertEqual(len([m for m in mail.outbox[count:] if self.case.cover.insurer.cancellation_email in m.to]), 0)

    def test_not_before_the_reply_time_and_not_after_a_reply(self):
        self.assertEqual(check_sla(now=self.later - timedelta(hours=2)).chased, [])
        ingest(inbound(subject=f"Re: {self.case.reference}", text="We are looking into it"))
        self.assertEqual(check_sla(now=self.later).chased, [])

    def test_a_failed_reminder_is_tried_again(self):
        from unittest import mock

        # The reminder to the insurer fails; the staff digest after it goes through.
        with mock.patch("cancellations.services.sla.EmailMessage.send", side_effect=[OSError("smtp down"), 1]):
            self.assertEqual(check_sla(now=self.later).chased, [])
        self.case.refresh_from_db()
        self.assertIsNone(self.case.insurer_chased_at)
        self.assertFalse(self.case.emails.filter(classification=C.CHASE).exists())
        self.assertEqual(check_sla(now=self.later).chased, [self.case.reference])

    def test_switched_off(self):
        with self.settings(CHASE_INSURER=False):
            self.assertEqual(check_sla(now=self.later).chased, [])
        self.assertFalse(any(self.case.cover.insurer.cancellation_email in m.to for m in mail.outbox))


@override_settings(CANCELLATIONS_SSO_SECRET="k" * 40, PORTAL_SSO_ENABLED=True,
                   PRODUCTION_PORTAL_URL="https://portal.test", PRODUCTION_PORTAL_TOKEN="t" * 40)
class StartFromPortalTests(TestCase):
    def setUp(self):
        self.user = make_user("jane")
        self.user.email = "staff@imoth.test"
        self.user.save()

    def sign_in(self, **new_case):
        import secrets
        import time

        from cancellations.services import sso

        now = int(time.time())
        claims = {"iss": sso.ISSUER, "aud": sso.AUDIENCE, "sub": "staff@imoth.test", "name": "Jane", "iat": now,
                  "exp": now + 60, "jti": secrets.token_urlsafe(18)}
        if new_case:
            claims["new_case"] = new_case
        return self.client.post(reverse("portal_sign_in"), {"token": sso.make_token(claims)})

    def test_request_cancellation_lands_on_new_cancellation_for_that_cover(self):
        r = self.sign_in(ref="IMR-00042", cert="C1234567")
        self.assertEqual(r["Location"], reverse("cancellations:case_create") + "?portal_ref=IMR-00042&cert=C1234567")
        page = self.client.get(r["Location"])
        self.assertContains(page, 'data-auto-ref="IMR-00042" data-auto-cert="C1234567"')
        r = self.sign_in(ref="IMR-00043", cert="C7654321")  # already signed in: still lands there
        self.assertIn("portal_ref=IMR-00043", r["Location"])

    def test_plain_sign_in_and_bad_values(self):
        self.assertEqual(self.sign_in()["Location"], reverse("cancellations:dashboard"))
        self.assertEqual(self.sign_in(ref="../../evil", cert="x")["Location"], reverse("cancellations:dashboard"))
        r = self.sign_in(ref="IMR-1", cert="<script>")
        self.assertTrue(r["Location"].endswith("portal_ref=IMR-1&cert="))
        self.client.force_login(self.user)
        page = self.client.get(reverse("cancellations:case_create"), {"portal_ref": "x y", "cert": "C1"})
        self.assertNotContains(page, "data-auto-ref")
