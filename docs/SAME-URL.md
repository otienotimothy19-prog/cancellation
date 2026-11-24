# Moving Cancellations to production.imoth.co.ke/cancellations

Cancellations moves from `cancellation-o6grb.ondigitalocean.app` to **`https://production.imoth.co.ke/cancellations/`**.
Its web service, worker and migrate job become components of the Production Portal's App Platform app. App Platform sends every request under `/cancellations` to Cancellations and removes that part of the path before Django sees it. `URL_PREFIX=/cancellations` tells Django to add it back to every link, redirect and cookie.

Nothing moves out of the database or the mailbox, and insurers notice nothing.

**Plan for:**
- **Time:** about 45 minutes, at night.
- **Downtime:** Cancellations may be unavailable for up to 10 minutes while the portal app redeploys.
- **Signing in again:** everyone signs in to Cancellations again once, because the cookie names change.

## Before the night (no effect on production)

1. **Copy the Cancellations environment variables.** Open the Cancellations app → **Settings**. Copy every environment variable of the `web` and `worker` components and the app-level ones into a private note. Secrets show as `EV[...]`: click **Edit** to reveal them, or have the originals ready (mailbox password, Spaces keys, `SECRET_KEY`, `PRODUCTION_PORTAL_TOKEN`, `CANCELLATIONS_SSO_SECRET`).
   **Use the same `SECRET_KEY`.** A new one would invalidate everything Django has signed with the old key.
2. **Find the database connection.** The app uses the managed cluster **`cancellation`**, database `defaultdb`, user `doadmin`. It stays where it is.

## At night

### 1. Deploy the code (Claude pushes both branches on your go)

- **Cancellations `same-url` → `main`.** The current app redeploys. Without `URL_PREFIX` it behaves as before, except that everyone signs in again once.
- **Production Portal `same-url` → `main`.** The portal's Cancellations link now goes through `/open/cancellations`; the old `/cancellations/open` keeps working.

Wait until both deploys show **Active**.

### 2. Stop the old worker

In the **Cancellations** app → **Settings**, delete the **`worker`** component and save. Keep the `web` component for now: it's your fallback.

This prevents two workers reading the mailbox. If both run for a few minutes it's harmless (each message is stored once), but don't leave them both running.

### 3. Add Cancellations to the Production Portal app

Open the Production Portal app in App Platform.

**a. Database.** Go to **Create → Create Resources From Source Code** or **Add Resource → Database**. Choose **Previously created DigitalOcean database** → cluster **`cancellation`**, database `defaultdb`, user `doadmin`, and name it `cxldb`.
Then open **Databases → `cancellation` → Settings → Trusted Sources** and add the **Production Portal** app.

**b. Web service.** Go to **Create → Create Resources From Source Code** → GitHub `otienotimothy19-prog/cancellation`, branch `main`.

| Setting | Value |
|---|---|
| Resource type | Web Service |
| Name | `cancellations-web` |
| Run command | `gunicorn config.wsgi --bind 0.0.0.0:8080 --workers 2 --timeout 60 --access-logfile -` |
| HTTP port | `8080` |
| HTTP request routes | **`/cancellations`**, with **Preserve path prefix OFF** |
| Health check | HTTP, path `/healthz` |
| Size | 1 vCPU / 1 GB, 1 instance (as now) |

**c. Worker.** Add the same repo and branch again.

| Setting | Value |
|---|---|
| Resource type | Worker |
| Name | `cancellations-worker` |
| Run command | `python manage.py run_worker` |
| Size | 1 vCPU / 0.5 GB, **exactly 1 instance** |

**d. Migrate job.** Add the same repo and branch again.

| Setting | Value |
|---|---|
| Resource type | Job |
| Name | `cancellations-migrate` |
| When to execute | **Before every deploy** |
| Run command | `python manage.py migrate --noinput` |

**e. Environment variables.** Put these on **each** of the three components, not app-level, so they never reach the portal itself.

- **Copy:** everything you copied before the night, unchanged (encrypted ones stay encrypted).
- **Change these:**

| Key | Value |
|---|---|
| `DATABASE_URL` | `${cxldb.DATABASE_URL}` |
| `URL_PREFIX` | `/cancellations` |
| `ALLOWED_HOSTS` | `production.imoth.co.ke` |
| `CSRF_TRUSTED_ORIGINS` | `https://production.imoth.co.ke` |
| `APP_BASE_URL` | `https://production.imoth.co.ke` (without `/cancellations`: links in emails add it) |
| `PRODUCTION_PORTAL_URL` | `https://production.imoth.co.ke` (unchanged if it was already this) |

**f. The portal's own setting.** On the Production Portal component, change:

| Key | Value |
|---|---|
| `CANCELLATIONS_APP_URL` | `https://production.imoth.co.ke/cancellations/` |

**g. Save.** App Platform builds and deploys everything. That takes about 5–10 minutes.

### 4. Check

1. `https://production.imoth.co.ke/cancellations/healthz` shows `ok`.
2. In the Production Portal, click **Cancellations** in the sidebar. You land on the Cancellations dashboard, signed in.
3. Open a case and the Unmatched Inbox. Check that **New Cancellation → Find the certificate** returns results.
4. Sign out, then sign in as **Admin** at `https://production.imoth.co.ke/cancellations/login/` and open **Settings**. Under Connections, *Insurer replies mailbox* should say *Last checked* within the last few minutes.
5. Check that the Production Portal still works as usual (dashboard, records).

## If something goes wrong

- **Roll back:**
  1. In the Production Portal app, delete the three `cancellations-*` components and set `CANCELLATIONS_APP_URL` back to `https://cancellation-o6grb.ondigitalocean.app/`.
  2. Add the worker back to the old Cancellations app (run command `python manage.py run_worker`).

  The old address works again straight away, because its `web` component was never removed.
- **Deploy fails:** the build log names the component. Send it to Claude.

## A few days later

Once everything has run smoothly, destroy the old **Cancellations** app (its `web` component and the app itself). Do **not** destroy the `cancellation` database cluster. The old `cancellation-o6grb.ondigitalocean.app` address then stops working, so update any bookmarks.
