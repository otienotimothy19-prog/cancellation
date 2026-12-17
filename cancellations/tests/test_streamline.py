"""Shorter process: fewer choices on New Cancellation, one-click linking, bulk dismiss, future-start covers."""

import datetime as dt

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from cancellations.models import CancellationCase, CaseEmail
from cancellations.reasons import DocType
from cancellations.services.inbound import ingest, trust_sender
from cancellations.services.workflow import S

from .factories import inbound, make_insurer, make_sent_case, make_user, pdf_upload

C = CaseEmail.Classification


class NewCancellationTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.client.force_login(self.user)
        self.insurer = make_insurer()

    def post(self, start, end, **extra):
        data = {
            "cover-client_name": "Peter Otieno", "cover-certificate_number": "C1000001", "cover-insurer": self.insurer.pk,
            "cover-start_date": start.isoformat(), "cover-end_date": end.isoformat(), "cover-premium": "36500",
            "case-reason_code": "CLIENT_REQUEST", "doc-file": pdf_upload(), "doc-doc_type": "SIGNED_REQUEST",
        }
        data.update(extra)
        return self.client.post(reverse("cancellations:case_create"), data)

    def test_cover_not_started_yet_is_cancelled_from_its_start(self):
        # Was a dead end: the locked effective date ("now") fell before the cover period.
        today = timezone.localdate()
        start, end = today + dt.timedelta(days=10), today + dt.timedelta(days=375)
        r = self.post(start, end)
        case = CancellationCase.objects.get()
        self.assertRedirects(r, case.get_absolute_url())
        self.assertEqual((case.effective_date, case.effective_time), (start, dt.time(0, 0)))

    def test_running_cover_still_uses_now(self):
        today = timezone.localdate()
        self.post(today - dt.timedelta(days=30), today + dt.timedelta(days=300))
        self.assertEqual(CancellationCase.objects.get().effective_date, today)

    def test_document_type_follows_the_reason(self):
        today = timezone.localdate()
        self.post(today - dt.timedelta(days=30), today + dt.timedelta(days=300), **{"doc-doc_type": ""})
        case = CancellationCase.objects.get()
        self.assertEqual(case.documents.get().type, DocType.SIGNED_REQUEST)

    def test_document_type_still_needed_when_the_reason_names_none(self):
        today = timezone.localdate()
        r = self.post(today - dt.timedelta(days=30), today + dt.timedelta(days=300), **{
            "doc-doc_type": "", "case-reason_code": "REPLACED", "case-new_policy_number": "NEW-1"})
        self.assertContains(r, "Choose the document type")
        self.assertFalse(CancellationCase.objects.exists())

    def test_form_page_lists_document_codes_for_the_script(self):
        page = self.client.get(reverse("cancellations:case_create"))
        self.assertContains(page, '"document_codes": ["SIGNED_REQUEST"]')


class QuickLinkTests(TestCase):
    """Replies from an address not on file wait in the Unmatched inbox with a suggested case."""

    def setUp(self):
        self.user = make_user()
        self.client.force_login(self.user)
        self.case = make_sent_case(self.user)
        self.insurer = self.case.cover.insurer
        self.email, _ = ingest(inbound(subject=f"Re: {self.case.reference}", from_email="Ryan <ryan@insurer-staff.test>",
                                       from_address="ryan@insurer-staff.test", text="Done."))

    def test_waits_with_a_suggestion(self):
        self.assertIsNone(self.email.case)
        self.assertEqual(self.email.suggested_case, self.case)
        page = self.client.get(reverse("cancellations:unmatched_detail", args=[self.email.pk]))
        self.assertContains(page, f"Sender checked — link to {self.case.reference}")

    def test_one_click_link_and_trust_the_sender(self):
        r = self.client.post(reverse("cancellations:unmatched_detail", args=[self.email.pk]), {
            "case": self.case.pk, "sender_checked": "on", "trust_sender": "on"}, follow=True)
        self.assertContains(r, "Future emails from ryan@insurer-staff.test")
        self.email.refresh_from_db()
        self.assertEqual(self.email.case, self.case)
        self.insurer.refresh_from_db()
        self.assertTrue(self.insurer.is_known_sender("ryan@insurer-staff.test"))
        self.assertTrue(self.case.events.filter(action="SENDER_TRUSTED").exists())
        # The next reply from that address attaches by itself (still only with SPF/DMARC passing).
        nxt, _ = ingest(inbound(subject=f"Re: {self.case.reference}", from_address="ryan@insurer-staff.test",
                                from_email="ryan@insurer-staff.test", message_id="<next@insurer-staff.test>"))
        self.assertEqual(nxt.case, self.case)

    def test_linking_without_trust_changes_nothing_else(self):
        self.client.post(reverse("cancellations:unmatched_detail", args=[self.email.pk]), {
            "case": self.case.pk, "sender_checked": "on"})
        self.insurer.refresh_from_db()
        self.assertFalse(self.insurer.is_known_sender("ryan@insurer-staff.test"))

    def test_trusted_sender_still_needs_authentication(self):
        trust_sender(self.insurer, "ryan@insurer-staff.test", self.user)
        forged, _ = ingest(inbound(subject=f"Re: {self.case.reference}", from_address="ryan@insurer-staff.test",
                                   from_email="ryan@insurer-staff.test", message_id="<forged@x.test>", headers={}))
        self.assertIsNone(forged.case)

    def test_trust_is_not_added_twice(self):
        self.assertTrue(trust_sender(self.insurer, "Ryan@Insurer-Staff.test", self.user))
        self.assertFalse(trust_sender(self.insurer, "ryan@insurer-staff.test", self.user))
        self.assertFalse(trust_sender(self.insurer, self.insurer.cancellation_email, self.user))
        self.assertEqual(self.insurer.known_sender_addresses.count("ryan@insurer-staff.test"), 1)


class BulkDismissTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.client.force_login(self.user)
        self.url = reverse("cancellations:unmatched_dismiss")
        self.news = [ingest(inbound(subject=f"Newsletter {n}", from_address="news@promo.test",
                                    from_email="news@promo.test", message_id=f"<n{n}@promo.test>"))[0] for n in range(3)]
        self.other, _ = ingest(inbound(subject="Something else", from_address="a@b.test", message_id="<o@b.test>"))
        self.case = make_sent_case(self.user)
        self.linked, _ = ingest(inbound(subject=f"Re: {self.case.reference}", message_id="<l@insurer.test>"))

    def classifications(self):
        return {e.pk: CaseEmail.objects.get(pk=e.pk).classification for e in [*self.news, self.other, self.linked]}

    def test_dismiss_ticked(self):
        r = self.client.post(self.url, {"ids": [self.news[0].pk, self.other.pk]}, follow=True)
        self.assertContains(r, "Dismissed 2 emails")
        c = self.classifications()
        self.assertEqual((c[self.news[0].pk], c[self.other.pk], c[self.news[1].pk]), (C.DISMISSED, C.DISMISSED, C.UNREVIEWED))

    def test_dismiss_all_from_a_sender(self):
        page = self.client.get(reverse("cancellations:unmatched_detail", args=[self.news[0].pk]))
        self.assertContains(page, "Dismiss all 3 from this sender")
        self.client.post(self.url, {"sender": "news@promo.test"})
        c = self.classifications()
        self.assertTrue(all(c[e.pk] == C.DISMISSED for e in self.news))
        self.assertEqual(c[self.other.pk], C.UNREVIEWED)

    def test_never_touches_emails_on_a_case(self):
        self.client.post(self.url, {"ids": [self.linked.pk]})
        self.assertEqual(self.classifications()[self.linked.pk], C.UNREVIEWED)
        self.client.post(self.url, {"sender": "claims@insurer.test"})
        self.assertEqual(self.classifications()[self.linked.pk], C.UNREVIEWED)

    def test_nothing_selected_and_method_and_role(self):
        r = self.client.post(self.url, {}, follow=True)
        self.assertContains(r, "Tick the emails")
        self.assertEqual(self.client.get(self.url).status_code, 405)
        self.client.force_login(make_user("norole", role=False))
        self.assertEqual(self.client.post(self.url, {"ids": [self.other.pk]}).status_code, 403)
        self.assertEqual(self.classifications()[self.other.pk], C.UNREVIEWED)

    def test_inbox_has_tick_boxes(self):
        page = self.client.get(reverse("cancellations:unmatched_list"))
        self.assertContains(page, 'name="ids"', count=4)


class WorkerTests(TestCase):
    def test_one_failing_job_does_not_stop_the_others(self):
        from unittest import mock

        from django.test import override_settings

        from cancellations.management.commands.run_worker import Command

        calls = []
        with override_settings(EMAIL_PROVIDER="zoho", SLA_CHECK_INTERVAL=300, PORTAL_CHECK_INTERVAL=300), \
                mock.patch("cancellations.management.commands.run_worker.poll", side_effect=lambda: calls.append("poll") or mock.Mock(fetched=0, error="")), \
                mock.patch("cancellations.management.commands.run_worker.check_sla", side_effect=RuntimeError("smtp down")), \
                mock.patch("cancellations.management.commands.run_worker.portal.enabled", return_value=True), \
                mock.patch("cancellations.management.commands.run_worker.portal.check_due", side_effect=lambda: calls.append("portal") or {}):
            last = {"sla": 0.0, "portal": 0.0}
            Command().run_once(last, now=1000.0)
            self.assertEqual(calls, ["poll", "portal"])  # SLA failed, the portal check still ran
            self.assertEqual(last["sla"], 1000.0)  # and the failing job waits for its interval
            Command().run_once(last, now=1060.0)
            self.assertEqual(calls, ["poll", "portal", "poll"])  # a minute later: only the mailbox again


class ClosedCaseReplyTests(TestCase):
    def test_reply_on_a_closed_case_can_be_marked_read(self):
        from cancellations.services.workflow import review_inbound_email

        user = make_user()
        self.client.force_login(user)
        case = make_sent_case(user)
        first, _ = ingest(inbound(subject=f"Re: {case.reference}", text="done"))
        review_inbound_email(first, C.CONFIRMATION, user, confirmed_effective_date=case.effective_date)
        late, _ = ingest(inbound(subject=f"Re: {case.reference}", text="here is the certificate", message_id="<late@insurer.test>"))
        page = self.client.get(case.get_absolute_url())
        self.assertContains(page, "Mark as read")  # was a permanent "Needs review" with no way to clear it
        self.assertContains(page, 'value="CERTIFICATE" selected')  # uploads now default to the certificate
        self.client.post(reverse("cancellations:email_review", args=[late.pk]), {"classification": "INFO"})
        late.refresh_from_db()
        case.refresh_from_db()
        self.assertEqual((late.classification, case.status), (C.INFO, S.CLOSED))


class InsurerFromPortalTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.client.force_login(self.user)
        self.url = reverse("cancellations:insurer_quick_add")

    def test_spelling_differences_still_match(self):
        from cancellations.services.portal import match_insurer

        direct, apa = make_insurer("DIRECTLINE ASSURANCE"), make_insurer("APA Insurance")
        insurers = [direct, apa]
        for name in ["Direct Line Assurance Co. Ltd", "DIRECTLINE ASSURANCE COMPANY LIMITED", "Directline Assurance Plc"]:
            with self.subTest(name):
                self.assertEqual(match_insurer(name, insurers), direct)
        self.assertEqual(match_insurer("APA INSURANCE (KENYA) LIMITED", insurers), apa)
        self.assertIsNone(match_insurer("Madison General Insurance", insurers))

    def test_add_from_the_form(self):
        from cancellations.models import Insurer

        r = self.client.post(self.url, {"name": "Madison General Insurance Kenya Ltd", "cancellation_email": "Cancel@Madison.test"}).json()
        insurer = Insurer.objects.get(pk=r["id"])
        self.assertEqual((r["ok"], r["existing"], insurer.cancellation_email, insurer.active, insurer.sla_hours),
                         (True, False, "cancel@madison.test", True, 72))
        again = self.client.post(self.url, {"name": "MADISON GENERAL INSURANCE KENYA LIMITED", "cancellation_email": ""}).json()
        self.assertEqual((again["ok"], again["id"], again["existing"]), (True, insurer.pk, True))  # no duplicate
        self.assertEqual(Insurer.objects.count(), 1)

    def test_needs_a_valid_email_and_the_role(self):
        from cancellations.models import Insurer

        r = self.client.post(self.url, {"name": "Madison Insurance", "cancellation_email": "not-an-email"}).json()
        self.assertFalse(r["ok"])
        self.assertTrue(r["errors"])
        self.assertFalse(Insurer.objects.exists())
        self.assertEqual(self.client.get(self.url).status_code, 405)
        self.client.force_login(make_user("norole", role=False))
        self.assertEqual(self.client.post(self.url, {"name": "X", "cancellation_email": "a@b.test"}).status_code, 403)

    def test_inactive_insurer_is_not_silently_reused(self):
        make_insurer("Madison Insurance", active=False)
        r = self.client.post(self.url, {"name": "Madison Insurance Ltd", "cancellation_email": "x@madison.test"}).json()
        self.assertFalse(r["ok"])
        self.assertIn("inactive", r["errors"][0])
