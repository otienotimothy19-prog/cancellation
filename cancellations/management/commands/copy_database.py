"""Copy every record of this app into another, empty database, then compare the two table by table.

Used to move Cancellations into the Production Portal's database cluster (docs/ONE-DATABASE.md):

    python manage.py copy_database --to "postgresql://user:pass@host:25060/imoth_cancellations?sslmode=require"
    python manage.py copy_database --to "..." --check      # compare only, copy nothing

The source is the database the app uses now (DATABASE_URL); nothing in it is changed. The copy
is all or nothing (one transaction) and refuses a target that already holds data. Sessions are
not copied (everyone signs in again); content types and permissions are recreated by migrate.
"""

import os
import tempfile

import dj_database_url
from django.apps import apps
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import DEFAULT_DB_ALIAS, connections

ALIAS = "copy_target"
SKIP = {"sessions.session", "contenttypes.contenttype", "auth.permission"}
# Created by the migrations themselves (see 0002): may already exist in the target, matched by name.
CREATED_BY_MIGRATE = {"auth.group": {"cancellations"}}


def copied_models():
    return [m for m in apps.get_models(include_auto_created=True)
            if m._meta.label_lower not in SKIP and m._meta.managed and not m._meta.proxy]


def same_database(a, b):
    key = lambda c: ((c.get("HOST") or "").lower(), str(c.get("PORT") or ""), str(c.get("NAME") or ""))  # noqa: E731
    return key(a) == key(b)


def where(conf):
    """host/name without the password, for messages."""
    return f"{conf.get('HOST') or 'local'}/{conf.get('NAME')}"


class Command(BaseCommand):
    help = "Copy all Cancellations data into another empty database and verify it (see docs/ONE-DATABASE.md)."

    def add_arguments(self, parser):
        parser.add_argument("--to", required=True, help="Target database URL (the new, empty database).")
        parser.add_argument("--check", action="store_true", help="Only compare source and target; copy nothing.")

    def handle(self, to, check=False, **options):
        target = self._connect(to)
        try:
            if not check:
                self._copy(target)
            self._verify(target)
        finally:
            self._forget()

    # -- setup -------------------------------------------------------------------------------
    def _connect(self, url):
        try:
            conf = dj_database_url.parse(url.strip(), conn_max_age=0)
        except Exception as exc:
            raise CommandError(f"That database URL could not be read: {exc}")
        source = connections[DEFAULT_DB_ALIAS].settings_dict
        if same_database(conf, source):
            raise CommandError("The target is the database the app already uses. Give the NEW database's URL.")
        filled = connections.configure_settings({DEFAULT_DB_ALIAS: dict(source), ALIAS: conf})
        connections.settings[ALIAS] = filled[ALIAS]
        try:
            connections[ALIAS].ensure_connection()
        except Exception as exc:
            self._forget()
            raise CommandError(f"Could not connect to {where(conf)}: {exc}")
        self.stdout.write(f"Source: {where(source)}\nTarget: {where(conf)}")
        return conf

    def _forget(self):
        if ALIAS in connections.settings:
            try:
                connections[ALIAS].close()
            except Exception:
                pass
            if hasattr(connections._connections, ALIAS):
                delattr(connections._connections, ALIAS)
            del connections.settings[ALIAS]

    # -- copy --------------------------------------------------------------------------------
    def _copy(self, target):
        self.stdout.write("Creating the tables in the target...")
        call_command("migrate", database=ALIAS, interactive=False, verbosity=0)
        for model in copied_models():
            rows = model._default_manager.using(ALIAS)
            allowed = CREATED_BY_MIGRATE.get(model._meta.label_lower)
            if allowed:
                rows = rows.exclude(name__in=allowed)
            if rows.exists():
                raise CommandError(f"The target already has data in {model._meta.db_table}. "
                                   "Copy only into a new, empty database.")
        fd, path = tempfile.mkstemp(suffix=".json")
        os.close(fd)
        try:
            self.stdout.write("Reading every record from the source...")
            with open(path, "w", encoding="utf-8") as dump:  # always UTF-8, whatever the server's locale
                call_command("dumpdata", exclude=["sessions", "contenttypes", "auth.permission"],
                             natural_foreign=True, natural_primary=True, stdout=dump, verbosity=0,
                             database=DEFAULT_DB_ALIAS)
            self.stdout.write("Writing them into the target (all or nothing)...")
            call_command("loaddata", path, database=ALIAS, verbosity=0)
        finally:
            os.remove(path)

    # -- verify ------------------------------------------------------------------------------
    def _verify(self, target):
        problems, total = [], 0
        self.stdout.write(f"\n{'Table':<40}{'source':>9}{'target':>9}")
        for model in sorted(copied_models(), key=lambda m: m._meta.db_table):
            src = model._default_manager.using(DEFAULT_DB_ALIAS)
            dst = model._default_manager.using(ALIAS)
            a, b = src.count(), dst.count()
            total += a
            ok = a == b
            # This app's own records keep their ids: they must be the very same rows.
            if ok and model._meta.app_label == "cancellations" and not model._meta.auto_created:
                ok = set(src.values_list("pk", flat=True)) == set(dst.values_list("pk", flat=True))
            if not ok:
                problems.append(model._meta.db_table)
            self.stdout.write(f"{model._meta.db_table:<40}{a:>9}{b:>9}{'' if ok else '   <-- differs'}")
        if problems:
            raise CommandError(f"The databases differ in: {', '.join(problems)}. Do NOT switch DATABASE_URL.")
        self.stdout.write(self.style.SUCCESS(
            f"\nAll {total} records match. It is safe to point DATABASE_URL at the target ({where(target)})."))
