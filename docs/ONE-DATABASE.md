# One database cluster for both apps

Cancellations' data moves from its own cluster **`cancellation`** into a new database **`imoth_cancellations`** inside the Production Portal's cluster **`certificate`**. Then the `cancellation` cluster can be deleted.

- **Separation:** both apps share one cluster, but each keeps its own database, so their tables never mix.
- **The portal:** not touched at any point.

**Plan for:**
- **Time:** about 30 minutes, at night.
- **Your part:** a few clicks and two console commands.
- **Downtime:** Cancellations restarts once (2–5 minutes) when it switches over.
- **Signing in again:** everyone signs in to Cancellations again once, because sessions are not copied.

The copy is done by `python manage.py copy_database`.
- **Source:** it reads everything from the database Cancellations uses now and changes nothing there.
- **Target:** it writes into the new database as one transaction (all or nothing), and refuses a database that already holds data.
- **Check:** it then compares every table, record count and record ids, and says plainly whether it is safe to switch.

## Before the night (no effect on production)

### 1. Create the new database

DigitalOcean → **Databases** → **`certificate`** → **Users & Databases** → **Databases** → **Add new database** → name **`imoth_cancellations`** → Save.

Nothing else changes in the cluster. The portal keeps using its own database.

### 2. Give Cancellations the new address, without switching yet

In `coral-app` → **Settings** → the **`cancellation2`** component → **Environment Variables** → **Edit**, add:

| Key | Value | Scope |
|---|---|---|
| `NEW_DATABASE_URL` | `postgresql://${certificate.USERNAME}:${certificate.PASSWORD}@${certificate.HOSTNAME}:${certificate.PORT}/imoth_cancellations?sslmode=require` | Run time |

The `${certificate.…}` parts are filled in by App Platform from the attached `certificate` database. Only the database name differs from the portal's. Nothing reads `NEW_DATABASE_URL` except the copy command, so the app behaves exactly as before. Saving redeploys `cancellation2` once.

**Check it:** in `cancellation2`'s **Console**, run
```
python -c "import os; u = os.environ['NEW_DATABASE_URL']; print(u.split('@')[-1])"
```
It should print something like `certificate-do-user-….db.ondigitalocean.com:25060/imoth_cancellations?sslmode=require`. If it shows `:/` with no host, the `${certificate.…}` names don't match your database component. Use the component's exact name as shown under Components.

### 3. Note where `DATABASE_URL` is set today

Under `coral-app` → Settings, check that:
- `imoth-certificate` (the portal) has **its own** `DATABASE_URL`;
- Cancellations' `DATABASE_URL` is `${cancellation.DATABASE_URL}`, either at app level or on each Cancellations component (`cancellation2`, the worker, the migrate job).

You'll change only Cancellations' value. Never change the portal's.

## At night

### 4. Copy and verify

Ask staff not to use Cancellations for the next 15 minutes. Then, in `cancellation2`'s **Console**:

```
python manage.py copy_database --to "$NEW_DATABASE_URL"
```

It prints the source and target, creates the tables, copies everything, and then lists every table with its counts. The last line must be:

```
All N records match. It is safe to point DATABASE_URL at the target (...).
```

- **"The target already has data":** something was already copied. Delete the `imoth_cancellations` database in DigitalOcean, create it again empty, and repeat this step.
- **"The databases differ in: …":** usually the worker read a new email during the copy. Run `python manage.py copy_database --to "$NEW_DATABASE_URL" --check` once more. If it still differs, delete and recreate the target database and repeat.

### 5. Switch

Wherever Cancellations' `DATABASE_URL` is set (step 3), change it from `${cancellation.DATABASE_URL}` to

```
postgresql://${certificate.USERNAME}:${certificate.PASSWORD}@${certificate.HOSTNAME}:${certificate.PORT}/imoth_cancellations?sslmode=require
```

Use scope **Run time**. If it's set at app level, double-check first that the portal has its own `DATABASE_URL` (step 3), so the portal isn't moved too.

Save. `coral-app` redeploys (2–5 minutes).

Emails that arrived between the copy and the switch are read again by the worker into the new database. Reading is safe to repeat: nothing is duplicated.

### 6. Check

1. Open `https://production.imoth.co.ke/cancellations/` and sign in through the portal. You see your cases, the Unmatched Inbox and the Insurers.
2. In `cancellation2`'s Console, confirm the app now uses the new database:
   ```
   python manage.py shell -c "from django.db import connection; print(connection.settings_dict['NAME'])"
   ```
   It prints `imoth_cancellations`.
3. As **Admin**, open **Settings → Connections**. *Insurer replies mailbox* shows a fresh *Last checked* with no problem.
4. Remove `NEW_DATABASE_URL` from `cancellation2`; it's no longer needed.

## If something goes wrong

Set Cancellations' `DATABASE_URL` back to `${cancellation.DATABASE_URL}` and save. The old cluster still has everything up to the copy. Anything entered after the switch would be missing there, so decide within the first day.

## A few days later

When all is well:
1. In `coral-app` → Settings, remove the **`cancellation`** database component.
2. DigitalOcean → Databases → **`cancellation`** → **Settings** → **Destroy**. Its backups go with it, so only do this once you're sure.

From then on, the `certificate` cluster's daily backups cover both apps.
