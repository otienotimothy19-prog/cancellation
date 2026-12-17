"""The cover's certificate PDF from the Production Portal goes with every cancellation request."""

import datetime as dt
import io
import urllib.error
from unittest import mock

from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from cancellations.models import CancellationCase
from cancellations.reasons import DocType
from cancellations.services import portal
from cancellations.services.workflow import S

from .factories import make_insurer, make_user, pdf_upload

PORTAL = {"PRODUCTION_PORTAL_URL": "https://portal.test", "PRODUCTION_PORTAL_TOKEN": "t" * 40}
PDF = b"%PDF-1.4 certificate C1234567"


class FakeResponse(io.BytesIO):
    def __init__(self, data, filename="C1234567.pdf"):
        super().__init__(data)
        self.headers = {"Content-Disposition": f'attachment; filename="{filename}"'}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def not_found():
    return urllib.error.HTTPError("https://portal.test", 404, "no", {}, io.BytesIO(b"{}"))


@override_settings(**PORTAL)
class PortalCertificateTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.user.email = "staff@imoth.test"
        self.user.save()
        self.client.force_login(self.user)
        self.insurer = make_insurer()

    def create(self, action="draft", **extra):
        today = timezone.localdate()
        data = {
            "cover-client_name": "Peter Otieno", "cover-certificate_number": "C1234567", "cover-insurer": self.insurer.pk,
            "cover-portal_ref": "IMR-00042", "cover-start_date": (today - dt.timedelta(days=30)).isoformat(),
            "cover-end_date": (today + dt.timedelta(days=300)).isoformat(), "case-reason_code": "CLIENT_REQUEST",
            "action": action,
        }
        data.update(extra)
        return self.client.post(reverse("cancellations:case_create"), data, follow=True)

    def test_attached_on_create_and_sent_to_the_insurer(self):
        with mock.patch("cancellations.services.portal.urllib.request.urlopen", return_value=FakeResponse(PDF)) as m:
            r = self.create(action="send")
        request = m.call_args.args[0]
        self.assertEqual(request.full_url, "https://portal.test/api/underwriting/v1/records/IMR-00042/certificate")
        self.assertEqual(request.get_header("Authorization"), "Bearer " + "t" * 40)
        case = CancellationCase.objects.get()
        doc = case.documents.get(type=DocType.PORTAL_CERTIFICATE)
        self.assertEqual(doc.original_name, "C1234567.pdf")
        self.assertEqual(case.status, S.SENT)
        self.assertEqual([a[0] for a in mail.outbox[0].attachments], ["C1234567.pdf"])  # no other document needed
        self.assertTrue(case.events.filter(action="PORTAL_CERTIFICATE_ATTACHED").exists())
        self.assertContains(r, "sent to")

    def test_no_certificate_in_the_portal_still_saves_and_sends(self):
        with mock.patch("cancellations.services.portal.urllib.request.urlopen", side_effect=not_found()):
            r = self.create(action="send")
        case = CancellationCase.objects.get()
        self.assertEqual(case.status, S.SENT)
        self.assertFalse(case.documents.exists())
        self.assertContains(r, "could not be fetched")
        self.assertTrue(case.events.filter(action="PORTAL_CERTIFICATE_MISSING").exists())

    def test_portal_down_is_not_fatal_and_the_button_retries(self):
        with mock.patch("cancellations.services.portal.urllib.request.urlopen", side_effect=urllib.error.URLError("down")):
            self.create()
        case = CancellationCase.objects.get()
        self.assertContains(self.client.get(case.get_absolute_url()), "Attach certificate from the portal")
        with mock.patch("cancellations.services.portal.urllib.request.urlopen", return_value=FakeResponse(PDF)):
            r = self.client.post(reverse("cancellations:case_portal_certificate", args=[case.pk]), follow=True)
        self.assertContains(r, "Attached C1234567.pdf")
        self.assertNotContains(r, "Attach certificate from the portal")  # once only
        with mock.patch("cancellations.services.portal.urllib.request.urlopen") as m:
            portal.attach_certificate(case, "staff@imoth.test")
        m.assert_not_called()

    def test_only_a_real_pdf_is_kept(self):
        with mock.patch("cancellations.services.portal.urllib.request.urlopen",
                        return_value=FakeResponse(b"<html>login page</html>")):
            self.create()
        self.assertFalse(CancellationCase.objects.get().documents.exists())

    def test_an_extra_upload_goes_too(self):
        with mock.patch("cancellations.services.portal.urllib.request.urlopen", return_value=FakeResponse(PDF)):
            self.create(action="send", **{"doc-file": pdf_upload("sale.pdf"), "doc-doc_type": DocType.PROOF_OF_SALE})
        self.assertEqual(sorted(a[0] for a in mail.outbox[0].attachments), ["C1234567.pdf", "sale.pdf"])

    def test_no_portal_record_no_fetch(self):
        with mock.patch("cancellations.services.portal.urllib.request.urlopen") as m:
            self.create(**{"cover-portal_ref": ""})
        m.assert_not_called()

    def test_preview_lists_the_attachments(self):
        today = timezone.localdate()
        res = self.client.post(reverse("cancellations:case_preview"), {
            "cover-client_name": "Peter Otieno", "cover-certificate_number": "C1234567", "cover-insurer": self.insurer.pk,
            "cover-portal_ref": "IMR-00042", "cover-start_date": (today - dt.timedelta(days=30)).isoformat(),
            "cover-end_date": (today + dt.timedelta(days=300)).isoformat(), "case-reason_code": "CLIENT_REQUEST",
            "doc-has_file": "0"}).json()
        self.assertTrue(res["ok"])
        self.assertEqual(res["attachments"], ["Certificate PDF from the Production Portal (record IMR-00042)"])

    def test_staff_cannot_pick_the_portal_type_by_hand(self):
        self.assertNotIn(DocType.PORTAL_CERTIFICATE, dict(DocType.STAFF_UPLOAD_CHOICES))
