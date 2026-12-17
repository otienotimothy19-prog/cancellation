"""One system: under the portal's address, Cancellations uses the portal's own key and address."""

import json
import os
import subprocess
import sys

from django.conf import settings
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from .factories import make_user

CODE = ("import django, json; django.setup(); from django.conf import settings as s;"
        "print(json.dumps([s.PRODUCTION_PORTAL_URL, s.PRODUCTION_PORTAL_TOKEN, s.PRODUCTION_PORTAL_TOKEN_SOURCE]))")


def portal_settings(**env):
    base = {k: v for k, v in os.environ.items()
            if k not in ("PRODUCTION_PORTAL_URL", "PRODUCTION_PORTAL_TOKEN", "CANCELLATIONS_API_TOKEN", "URL_PREFIX",
                         "APP_BASE_URL", "DATABASE_URL")}
    base.update(DJANGO_SETTINGS_MODULE="config.settings", SECRET_KEY="x", **env)
    out = subprocess.run([sys.executable, "-c", CODE], env=base, cwd=str(settings.BASE_DIR),
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out.strip().splitlines()[-1])


KEY, OLD = "k" * 40, "o" * 40


class SharedKeyTests(SimpleTestCase):
    def test_one_key_and_address_under_the_portal(self):
        self.assertEqual(
            portal_settings(URL_PREFIX="/cancellations", APP_BASE_URL="https://production.imoth.co.ke/",
                            CANCELLATIONS_API_TOKEN=KEY),
            ["https://production.imoth.co.ke", KEY, "CANCELLATIONS_API_TOKEN"])

    def test_the_portals_key_wins_over_an_old_copy(self):
        # The 401 of 17 Dec: a stale PRODUCTION_PORTAL_TOKEN no longer matters once the shared key is visible.
        self.assertEqual(portal_settings(CANCELLATIONS_API_TOKEN=KEY, PRODUCTION_PORTAL_TOKEN=OLD)[1:],
                         [KEY, "CANCELLATIONS_API_TOKEN"])

    def test_separate_apps_still_work_with_a_copy(self):
        self.assertEqual(
            portal_settings(PRODUCTION_PORTAL_URL="https://portal.example/", PRODUCTION_PORTAL_TOKEN=OLD),
            ["https://portal.example", OLD, "PRODUCTION_PORTAL_TOKEN"])

    def test_no_prefix_no_guessed_address(self):
        self.assertEqual(portal_settings(APP_BASE_URL="https://cxl.example", CANCELLATIONS_API_TOKEN=KEY)[0], "")


class SettingsPageShowsTheKeySource(TestCase):
    @override_settings(PRODUCTION_PORTAL_URL="https://production.imoth.co.ke", PRODUCTION_PORTAL_TOKEN=KEY,
                       PRODUCTION_PORTAL_TOKEN_SOURCE="CANCELLATIONS_API_TOKEN")
    def test_shared_key_is_named(self):
        admin = make_user("boss")
        admin.is_superuser = True
        admin.save()
        self.client.force_login(admin)
        page = self.client.get(reverse("cancellations:settings"))
        self.assertContains(page, "key shared with the portal (CANCELLATIONS_API_TOKEN)")
        self.assertNotContains(page, KEY)
