"""Cancellations that confirm themselves, and how to undo one.

A reply confirms its case automatically only when all of these hold:
  * it was attached to the case automatically by the case's own address, its reference in the
    subject, or the email thread (not by a policy number found in the text, and not linked by hand);
  * the sender is verified: a known address of the insurer AND the mail provider's SPF/DMARC passed;
  * the case is waiting for the insurer (Sent, or Query);
  * the insurer's own words are a clear confirmation (services/suggest.py): no question, no refusal,
    no "not yet", "pending" or "will be cancelled".
Anything else waits for a person, as before. An automatic confirmation is marked on the case and can
be undone for AUTO_CONFIRM_UNDO_DAYS days.
"""

import logging
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from ..models import CancellationCase, CaseEmail, Cover
from .suggest import CONFIRMATION, new_text, suggest
from .workflow import S, TransitionError, log_event, review_inbound_email

logger = logging.getLogger(__name__)

AUTO_METHODS = {
    CaseEmail.MatchedBy.PLUS_ADDRESS, CaseEmail.MatchedBy.SUBJECT_REFERENCE, CaseEmail.MatchedBy.THREAD_HEADERS,
}


def auto_confirm(email):
    """Confirm the reply's case if it is unmistakably a confirmation. Returns the case, or None."""
    if not settings.AUTO_CONFIRM_REPLIES:
        return None
    if (email.direction != CaseEmail.Direction.INBOUND or email.case_id is None or not email.sender_verified
            or email.matched_by not in AUTO_METHODS or email.classification != CaseEmail.Classification.UNREVIEWED):
        return None
    case = CancellationCase.objects.select_related("cover").get(pk=email.case_id)
    if case.status not in (S.SENT, S.QUERY) or not case.effective_date:
        return None
    if suggest(email.body) != CONFIRMATION:
        return None
    words = " ".join(new_text(email.body).split())[:120]
    try:
        review_inbound_email(
            email, CaseEmail.Classification.CONFIRMATION, None,
            note=f"Confirmed automatically from {email.from_email}'s reply.",
            confirmed_effective_date=case.effective_date,
        )
    except TransitionError as exc:  # e.g. the date falls outside the cover: leave it for a person
        logger.info("Not auto-confirming %s: %s", case.reference, exc)
        return None
    now = timezone.now()
    CancellationCase.objects.filter(pk=case.pk).update(auto_confirmed_at=now)
    case.refresh_from_db()
    log_event(case, "AUTO_CONFIRMED", None, case.status, case.status,
              f"The insurer wrote “{words}”. Confirmed and closed automatically; undo on this case within "
              f"{settings.AUTO_CONFIRM_UNDO_DAYS} days if that was wrong.", email)
    return case


def can_undo(case, now=None):
    if not case.auto_confirmed_at or case.status != S.CLOSED:
        return False
    return (now or timezone.now()) - case.auto_confirmed_at <= timedelta(days=settings.AUTO_CONFIRM_UNDO_DAYS)


@transaction.atomic
def undo_auto_confirm(case, actor):
    """Put an automatically confirmed case back to where it was, with the reply back to review."""
    case = CancellationCase.objects.select_for_update().select_related("cover").get(pk=case.pk)
    if not case.auto_confirmed_at or case.status != S.CLOSED:
        raise TransitionError("Only an automatic confirmation can be undone.")
    if not can_undo(case):
        raise TransitionError(f"Automatic confirmations can only be undone within {settings.AUTO_CONFIRM_UNDO_DAYS} days.")
    marked = case.events.filter(action="MARKED_CONFIRMED").order_by("-timestamp").first()
    back_to = marked.from_status if marked and marked.from_status in (S.SENT, S.QUERY) else S.SENT
    email = marked.email if marked else None
    CancellationCase.objects.filter(pk=case.pk).update(
        status=back_to, confirmed_at=None, confirmed_effective_date=None, refund_amount=None, auto_confirmed_at=None,
        portal_status="", portal_checked_at=None, updated_at=timezone.now(),
    )
    cover = case.cover
    others = cover.cases.exclude(pk=case.pk).filter(confirmed_at__isnull=False).exists()
    if cover.status == Cover.Status.CANCELLED and not others:
        cover.status = Cover.Status.ACTIVE
        cover.save(update_fields=["status"])
    if email is not None:
        CaseEmail.objects.filter(pk=email.pk).update(classification=CaseEmail.Classification.UNREVIEWED,
                                                     reviewed_by=None, reviewed_at=None)
    log_event(case, "AUTO_CONFIRM_UNDONE", actor, S.CLOSED, back_to,
              "Automatic confirmation undone: the cover is active again and the reply is back to review.", email)
    case.refresh_from_db()
    return case
