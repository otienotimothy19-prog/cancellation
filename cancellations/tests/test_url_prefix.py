"""Served under /cancellations on a shared address (App Platform strips the prefix before Django)."""

from django.test import TestCase, override_settings
from django.urls import reverse, set_script_prefix

from .factories import make_user

PREFIXED = {"FORCE_SCRIPT_NAME": "/cancellations", "SESSION_COOKIE_PATH": "/cancellations/",
            "CSRF_COOKIE_PATH": "/cancellations/"}


@override_settings(**PREFIXED)
class UrlPrefixTests(TestCase):
    def setUp(self):
        set_script_prefix("/cancellations/")  # the real server does this on every request
        self.addCleanup(set_script_prefix, "/")

    def test_links_and_redirects_carry_the_prefix(self):
        r = self.client.get("/cases/")  # what Django receives after the prefix is stripped
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r["Location"], "/cancellations/login/?next=/cancellations/cases/")
        page = self.client.get("/login/")
        self.assertContains(page, 'name="next"')
        self.client.force_login(make_user())
        dash = self.client.get("/")
        self.assertContains(dash, 'href="/cancellations/cases/"')
        self.assertContains(dash, 'action="/cancellations/logout/"')
        self.assertNotContains(dash, 'href="/cases/"')

    def test_cookies_stay_on_the_prefix_with_their_own_names(self):
        user = make_user()
        user.set_password("Pass-word-12345")
        user.save()
        page = self.client.get("/login/")
        csrf = page.cookies["imoth_cxl_csrf"]
        self.assertEqual(csrf["path"], "/cancellations/")
        r = self.client.post("/login/", {"username": user.username, "password": "Pass-word-12345"})
        self.assertEqual(r["Location"], "/cancellations/")
        session = r.cookies["imoth_cxl_session"]
        self.assertEqual(session["path"], "/cancellations/")
        self.assertNotIn("sessionid", r.cookies)

    def test_health_check_is_not_prefixed(self):
        self.assertEqual(self.client.get("/healthz").content, b"ok")


class NoPrefixTests(TestCase):
    def test_unchanged_without_prefix(self):
        self.assertEqual(reverse("cancellations:case_list"), "/cases/")
        self.assertEqual(self.client.get("/cases/")["Location"], "/login/?next=/cases/")


@override_settings(ALLOWED_HOSTS=["production.imoth.co.ke"])
class HealthCheckTests(TestCase):
    def test_health_check_answers_on_the_internal_ip(self):
        r = self.client.get("/healthz", HTTP_HOST="100.127.21.79:8080")
        self.assertEqual((r.status_code, r.content), (200, b"ok"))

    def test_other_pages_still_check_the_host(self):
        self.assertEqual(self.client.get("/login/", HTTP_HOST="100.127.21.79:8080").status_code, 400)


class GunicornStaticUrlTests(TestCase):
    def test_static_files_carry_the_prefix_when_loaded_like_gunicorn(self):
        # gunicorn loads config.wsgi, which reads settings before any script prefix is set.
        import os
        import subprocess
        import sys

        from django.conf import settings as current

        code = ("from django.core.wsgi import get_wsgi_application; get_wsgi_application();"
                "from django.conf import settings; from whitenoise.middleware import WhiteNoiseMiddleware;"
                "print(settings.STATIC_URL, WhiteNoiseMiddleware(lambda r: None).static_prefix)")
        env = {**os.environ, "DJANGO_SETTINGS_MODULE": "config.settings", "SECRET_KEY": "x", "DEBUG": "false",
               "URL_PREFIX": "/cancellations", "ALLOWED_HOSTS": "production.imoth.co.ke"}
        env.pop("DATABASE_URL", None)
        out = subprocess.run([sys.executable, "-c", code], env=env, cwd=str(current.BASE_DIR),
                             capture_output=True, text=True, check=True).stdout.split()
        self.assertEqual(out, ["/cancellations/static/", "/static/"])
