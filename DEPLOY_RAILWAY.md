# Deploy CarTrack / Van Tracking System to Railway

This package is prepared for Railway using Flask, Gunicorn, SQLite, and one Railway persistent Volume.

## 1. Prepare the project repository

1. Extract `Van_Tracking_Railway_Ready.zip`.
2. Keep the contents of the `van_tracking_railway` folder together. The `Dockerfile`, `app.py`, `database.py`, `schema.sql`, `tracking.db`, `templates/`, and `static/` must be at the project root.
3. Upload this folder to a GitHub repository. Do not upload a local `.venv` or any private files.

## 2. Create the Railway service

1. Sign in at https://railway.com/.
2. Select **New Project** → **Deploy from GitHub Repo**.
3. Connect GitHub if prompted, then select the repository containing this project's root files.
4. Railway will detect the included `Dockerfile` and build the Flask app. Leave the Dockerfile's start command as-is; it already listens on Railway's injected `PORT`.

## 3. Attach persistent storage (important)

SQLite data and driver licence/biodata uploads must be on a persistent Volume. Without this, the database and documents can be lost when the container is replaced.

1. Open the Railway project canvas and select **New** → **Volume** (or use the service's storage option).
2. Attach the Volume to this web service.
3. Set its **Mount Path** to exactly `/data`.
4. The app automatically detects Railway's `RAILWAY_VOLUME_MOUNT_PATH` variable and stores `tracking.db` and driver uploads there.

On the first service start with an empty Volume, the application copies the bundled `tracking.db` into `/data` once. Subsequent starts use the persistent copy and do not overwrite it.

## 4. Set production environment variables

Open the service → **Variables** and add:

| Variable | Value |
|---|---|
| `CARTRACK_SECRET_KEY` | A long random secret (generate one locally; do not reuse a password) |
| `CARTRACK_COOKIE_SECURE` | `1` |
| `CARTRACK_DEBUG` | `0` |
| `CARTRACK_ADMIN_PASSWORD` | A new private password for the bundled `admin` account (8–128 characters) |
| `CARTRACK_DEMO_PASSENGER_PASSWORD` | A new private password for the bundled `juan` account (8–128 characters) |
| `CARTRACK_DEMO_DRIVER_PASSWORD` | A new private password for the bundled `pedro` driver account (8–128 characters) |

Generate a secret key on Windows PowerShell with:

```powershell
python -c "import secrets; print(secrets.token_hex(32))"
```

Copy the output into `CARTRACK_SECRET_KEY`. Generate your own strong passwords for the three demo accounts. Do not put these values in source code, GitHub, screenshots, or this ZIP.

The three demo-password variables are optional for local testing but are strongly recommended before making the site public. When set, the matching bundled account password is updated to the supplied value during startup. The environment values should remain set after deployment so those accounts keep the configured passwords after restarts.

## 5. Configure the health check and public domain

1. In service settings, set **Healthcheck Path** to `/health`.
2. Open **Networking** and choose **Generate Domain**.
3. Wait for the deployment to finish, then open the generated `*.up.railway.app` address.
4. Test `/health` first; it should return `{"status":"ok"}`. Then test passenger login, driver login, admin pages, booking, and driver document upload.

## 6. Important operating notes

- Keep this service at **one replica** and keep the Gunicorn worker count at **one**. The app uses a single SQLite database and one live-tracking background thread. Do not horizontally scale this SQLite configuration.
- Railway's Free plan services sleep when idle. On that plan, simulated vehicle movement pauses while the service is asleep and resumes after a request wakes it.
- The app's map routes use external routing/geocoding services. Those services can rate-limit requests or be temporarily unavailable; the app should be tested with real deployed network access.
- The bundled database is retained so the existing sample records are available after first boot. Back up the Railway Volume before replacing or deleting it.
- This is a school-project prototype. Its payment choices record a selected method; they do not process real payments. Its map movement is simulated and is not a live GPS feed from a physical van.

## 7. Updating the app later

Push code changes to the connected GitHub repository. Railway will build and deploy the new version. Keep the `/data` Volume attached and do not delete it; the persistent database and uploaded documents live there, not in the code repository.
