from django.http import HttpResponse


class HealthCheckMiddleware:
    """Answer /healthz before any host or security checks.

    App Platform's health checker calls the container by its internal IP (which changes on every
    deploy), so a normal request would be refused by ALLOWED_HOSTS. The answer reveals nothing.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path_info == "/healthz" and request.method in ("GET", "HEAD"):
            return HttpResponse("ok", content_type="text/plain")
        return self.get_response(request)
