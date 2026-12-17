import logging

from django.contrib import messages
from django.contrib.auth import login
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme

from .permissions import has_cancellations_role
from .services import sso

logger = logging.getLogger(__name__)


@csrf_exempt  # posted from the Production Portal; the signed, single-use pass is the protection
@never_cache
@require_POST
def portal_sign_in(request):
    """Sign in with a pass from the Production Portal (see services/sso.py)."""
    try:
        claims = sso.verify(request.POST.get("token", ""))
    except sso.SsoError as exc:
        logger.warning("Production Portal sign-in refused: %s", exc)
        return render(request, "registration/sso_problem.html", {"problem": str(exc)}, status=400)
    user, problem = sso.user_for(claims)
    if problem:
        logger.warning("Production Portal sign-in refused for %s: %s", claims["sub"], problem)
        return render(request, "registration/sso_problem.html", {"problem": problem}, status=403)
    if not has_cancellations_role(user):
        logger.info("Production Portal sign-in without access: %s", user.email)
        return render(request, "registration/sso_problem.html", {
            "problem": f"{user.email} does not have access to Cancellations yet. "
                       "Ask an administrator to add you to the cancellations group.",
        }, status=403)
    target = _landing(claims)
    if request.user.is_authenticated and request.user.pk == user.pk:
        # Already signed in as this person: keep the session, so open tabs keep working.
        return redirect(target)
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    logger.info("Signed in from the Production Portal: %s", user.email)
    messages.success(request, "Signed in from the Production Portal.")
    return redirect(target)


def _landing(claims):
    """Where a portal sign-in lands: New Cancellation for a "Request cancellation", else the dashboard."""
    from urllib.parse import urlencode

    new_case = claims.get("new_case")
    if isinstance(new_case, dict):
        params = new_case_params(new_case.get("ref"), new_case.get("cert"))
        if params:
            return f"{reverse('cancellations:case_create')}?{urlencode(params)}"
    return reverse("cancellations:dashboard")


def new_case_params(ref, cert):
    """Validated ?portal_ref=&cert= for opening New Cancellation on a portal record, or {}."""
    import re

    ref, cert = str(ref or "").strip(), str(cert or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", ref):
        return {}
    return {"portal_ref": ref, "cert": cert if re.fullmatch(r"[A-Za-z0-9 /._-]{3,60}", cert) else ""}


def csrf_failure(request, reason=""):
    """A form was sent from a page that is out of date (usually another tab signed in since).

    Sign-out gets a fresh Sign out button; anything else asks the person to reload. Nothing is changed.
    """
    logger.info("Out-of-date form refused on %s: %s", request.path, reason)
    return render(request, "registration/csrf_failure.html", {
        "logging_out": request.path == reverse("logout"),
        "back": request.META.get("HTTP_REFERER", "") if url_has_allowed_host_and_scheme(
            request.META.get("HTTP_REFERER", ""), allowed_hosts={request.get_host()},
            require_https=request.is_secure()) else "",
    }, status=403)
