"""SLA follow-up for requests the insurer has not answered.

A SENT case with no insurer reply (no inbound email since the last request or follow-up):
  1. once insurer.sla_hours have passed  -> email a reminder to the staff member (one digest per person)
  2. SLA_STALE_AFTER_REMINDER_HOURS later -> flag the case STALE
A reply clears the flag (see workflow.note_reply_received). Hours are wall-clock hours.
"""

import logging
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import timedelta

from django.conf import settings
from django.core.mail import EmailMessage
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.urls import reverse
from django.utils import timezone

from ..models import CancellationCase, CaseEmail
from .workflow import S, log_event

logger = logging.getLogger(__name__)


@dataclass
class SlaResult:
    chased: list = field(default_factory=list)  # insurer reminded (case references)
    reminded: list = field(default_factory=list)  # case references
    flagged_stale: list = field(default_factory=list)
    no_recipient: list = field(default_factory=list)


def awaiting_reply():
    replies = CaseEmail.objects.filter(
        case=OuterRef("pk"), direction=CaseEmail.Direction.INBOUND, received_at__gte=OuterRef("last_sent_at"),
    )
    return (CancellationCase.objects.filter(status=S.SENT, last_sent_at__isnull=False)
            .annotate(has_reply=Exists(replies)).filter(has_reply=False)
            .select_related("cover__insurer", "created_by"))


def recipient_for(case):
    return (case.created_by.email or "").strip() or settings.SLA_ALERT_EMAIL


def check_sla(now=None):
    now = now or timezone.now()
    grace = timedelta(hours=settings.SLA_STALE_AFTER_REMINDER_HOURS)
    result = SlaResult()
    to_remind = defaultdict(list)

    for case in awaiting_reply():
        if now < case.sla_due_at:
            continue
        if settings.CHASE_INSURER and case.insurer_chased_at is None:
            try:
                _chase_insurer(case, now, result)
            except Exception:  # the claim rolled back: tried again next time
                logger.exception("Could not remind the insurer for %s", case.reference)
        if case.sla_reminder_sent_at is None:
            to = recipient_for(case)
            if to:
                to_remind[to].append(case)
            else:
                result.no_recipient.append(case.reference)
        elif not case.is_stale and now >= case.sla_reminder_sent_at + grace:
            _flag_stale(case, now, result)

    for to, cases in to_remind.items():
        _send_reminder(to, cases, now, result)
    if result.no_recipient:
        logger.warning("SLA reminder has no recipient (set the user's email or SLA_ALERT_EMAIL): %s",
                       ", ".join(result.no_recipient))
    return result


def _chase_insurer(case, now, result):
    """Remind the insurer once, on the request's email thread. The claim and the email go together."""
    from email.utils import make_msgid

    with transaction.atomic():
        if not CancellationCase.objects.filter(pk=case.pk, status=S.SENT, insurer_chased_at__isnull=True).update(
                insurer_chased_at=now):
            return
        insurer = case.cover.insurer
        last = (case.emails.filter(direction=CaseEmail.Direction.OUTBOUND,
                                   classification__in=[CaseEmail.Classification.REQUEST, CaseEmail.Classification.FOLLOW_UP])
                .order_by("-received_at").first())
        subject = f"Reminder: {last.subject}" if last else f"Reminder: cancellation request {case.reference}"
        if case.reference.lower() not in subject.lower():
            subject += f" [{case.reference}]"
        sent = timezone.localtime(case.last_sent_at)
        body = (
            f"Dear {insurer.name} Cancellations Team,\n\n"
            f"We have not yet received a reply to our cancellation request {case.reference} "
            f"({case.cover.number_label.lower()}, {case.cover.client_name}) sent on {sent:%d %B %Y at %H:%M}.\n\n"
            "Please confirm the cancellation, the effective date and any refund of unearned premium, or let us "
            f"know if you need anything further. Kindly keep the reference {case.reference} in the subject.\n\n"
            "Kind regards,\nIMOTH Cancellations\n"
        )
        thread = [e.message_id for e in case.emails.order_by("received_at") if e.message_id.startswith("<")]
        message_id = make_msgid(idstring=case.plus_token, domain=settings.MAIL_DOMAIN)
        headers = {"Message-ID": message_id, "X-IMOTH-Reference": case.reference}
        if last and last.message_id.startswith("<"):
            headers["In-Reply-To"] = last.message_id
        if thread:
            headers["References"] = " ".join(thread[-10:])
        email = CaseEmail.objects.create(
            case=case, direction=CaseEmail.Direction.OUTBOUND, message_id=message_id,
            in_reply_to=headers.get("In-Reply-To", ""), references=headers.get("References", ""),
            from_email=settings.DEFAULT_FROM_EMAIL, to_emails=insurer.cancellation_email,
            cc_emails=", ".join(insurer.cc_addresses), subject=subject, body=body,
            classification=CaseEmail.Classification.CHASE, sender_verified=True,
        )
        log_event(case, "INSURER_CHASED", None, case.status, case.status,
                  f"No reply within {insurer.sla_hours} h; reminder emailed to {insurer.cancellation_email}", email)
        EmailMessage(subject=subject, body=body, from_email=settings.DEFAULT_FROM_EMAIL,
                     to=[insurer.cancellation_email], cc=insurer.cc_addresses, reply_to=[case.reply_to_address],
                     headers=headers).send(fail_silently=False)  # last: a failure rolls everything back
    result.chased.append(case.reference)


@transaction.atomic
def _flag_stale(case, now, result):
    # Conditional update so two workers can never flag (and log) the same case twice.
    if CancellationCase.objects.filter(pk=case.pk, status=S.SENT, is_stale=False).update(is_stale=True, stale_at=now):
        hours = (now - case.last_sent_at).total_seconds() / 3600
        log_event(case, "FLAGGED_STALE", None, case.status, case.status,
                  f"No insurer reply {hours:.0f} h after sending (SLA {case.cover.insurer.sla_hours} h); reminder sent "
                  f"{timezone.localtime(case.sla_reminder_sent_at):%d %b %H:%M}")
        result.flagged_stale.append(case.reference)


def _send_reminder(to, cases, now, result):
    with transaction.atomic():
        claimed = [c for c in cases if CancellationCase.objects.filter(
            pk=c.pk, status=S.SENT, sla_reminder_sent_at__isnull=True).update(sla_reminder_sent_at=now)]
        if not claimed:
            return
        lines = []
        for c in claimed:
            sent = timezone.localtime(c.last_sent_at)
            url = settings.APP_BASE_URL.rstrip("/") + reverse("cancellations:case_detail", args=[c.pk]) if settings.APP_BASE_URL else ""
            lines.append(
                f"- {c.reference}  {c.cover.client_name}, {c.cover.number_label.lower()}, {c.cover.insurer}\n"
                f"  sent {sent:%d %b %Y %H:%M}, SLA {c.cover.insurer.sla_hours} h, insurer: {c.cover.insurer.cancellation_email}"
                + (f"\n  {url}" if url else "")
            )
        n = len(claimed)
        stale_in = settings.SLA_STALE_AFTER_REMINDER_HOURS
        body = (
            f"The insurer has not replied to {n} cancellation request{'s' if n != 1 else ''} within the SLA:\n\n"
            + "\n".join(lines)
            + ("\n\nThe insurer has been reminded automatically. " if settings.CHASE_INSURER else "\n\nPlease chase the insurer. ")
            + "Check the Unmatched inbox in case the reply arrived but was not "
            f"matched. Unanswered cases will be flagged STALE in {stale_in} hour{'s' if stale_in != 1 else ''}.\n"
        )
        EmailMessage(
            subject=f"[IMOTH Cancellations] {n} request{'s' if n != 1 else ''} awaiting insurer reply",
            body=body, from_email=settings.DEFAULT_FROM_EMAIL, to=[to],
        ).send(fail_silently=False)  # failure rolls back the claim, so the next run retries
        for c in claimed:
            log_event(c, "SLA_REMINDER", None, c.status, c.status, f"No reply within {c.cover.insurer.sla_hours} h; reminder emailed to {to}")
            result.reminded.append(c.reference)
