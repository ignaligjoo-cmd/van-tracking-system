# CarTrack

Flask + SQLite web app with Login (User/Admin), Schedule of Trips with a live
map and ETA, Bookings with distance-based fare (KM-A to KM-B), and
Notifications that report whether a booked ride is on time or delayed.

## Features
- **Login** — separate User (passenger) and Admin roles. Users can self-register.
- **Schedule of Trips** — table + live Leaflet map. A background thread moves
  any "Departed" trip along its route every few seconds and recalculates ETA,
  simulating live GPS without needing real hardware.
- **Bookings** — passenger picks a trip, enters KM-A (boarding) and KM-B
  (drop-off), fare is calculated live (`base fare + rate x distance`) and
  saved with the booking.
- **Notifications** — every booking, cancellation, delay, and "on time"
  update from the admin creates a notification. The Notifications page also
  shows a live status card per active booking.
- **Driver Portal** — drivers can log in to view assigned trips and a verified
   list of confirmed passengers, booking references, and seats for boarding.
- **Receipts and Cancellation Policy** — passengers receive a printable receipt
   after booking. Pending bookings may be cancelled within 30 minutes after
   booking and only before the scheduled departure. Confirmed bookings cannot
   be cancelled, and cancellations are non-refundable.
- **Security** — passwords are hashed and require 8–128 characters on
  registration, forms require CSRF tokens, and session cookies use HttpOnly
  and SameSite settings.
- **Payments** — payment methods are recorded for the prototype; no payment
  provider or real transaction processing is connected.

## Project Structure
```
bus_van_tracking/
├── app.py              # Flask routes + live-tracking simulation thread
├── database.py         # SQLite connection + seed data
├── schema.sql           # Table definitions
├── requirements.txt
├── static/css/style.css
└── templates/           # login, register, schedule, bookings, notifications, admin pages
```

## Setup (VS Code / Windows)
1. Open this folder in VS Code.
2. Open a terminal and create/activate a virtual environment (optional but recommended):
   ```
   python -m venv venv
   venv\Scripts\activate
   ```
   > If you see "Python was not found", use the full path to python.exe
   > (e.g. `C:\Users\<you>\AppData\Local\Programs\Python\Python3x\python.exe`)
   > instead of the Windows Store alias.
3. Install dependencies:
   ```
   pip install -r requirements.txt
   ```
4. Run the app:
   ```
   python app.py
   ```
5. Open **http://127.0.0.1:5000** in your browser.

The database file `tracking.db` is created automatically on first run with
demo accounts and sample Van trips (Cantilan ↔ Butuan City).
Debug mode is off by default, and the tracker starts without Flask's
auto-reloader to avoid duplicate simulation threads. For local development,
set `$env:CARTRACK_DEBUG = "1"` before running if you need debug output.

For a deployment, set a private, persistent `CARTRACK_SECRET_KEY` through the
hosting environment and enable `CARTRACK_COOKIE_SECURE=1` only when serving
over HTTPS. If no key is set, a random key is generated at startup; sessions
will be invalidated after a restart. Never commit production secrets.

Run the focused automated tests with:
```
python -m unittest discover -s tests -v
```

## Demo Accounts
| Role  | Username | Password |
|-------|----------|----------|
| Admin | admin    | admin123 |
| User  | juan     | user123  |
| Driver | pedro   | driver123 |

These are local/demo-only credentials. Before making the Railway site public, set the three replacement-password environment variables described in `DEPLOY_RAILWAY.md`.

## Demo Flow
1. Log in as **admin** → click **Depart** on a trip → its status becomes
   "Departed" and the background thread starts moving it.
2. Log in as **juan** (or register a new passenger) → **Schedule** shows the
   vehicle moving on the live map with a live ETA.
3. Click **Book** on a trip → enter KM-A / KM-B → fare updates instantly →
   request booking. Online payment choices are demo records only, not real
   payments.
4. Back on admin, set a trip's status to **Delayed** with a delay in minutes
   → the passenger's **Notifications** page immediately shows the delay.

## Fare Formula
```
fare = base_fare (₱15) + distance_km x rate_per_km (₱2.50)
```
Both constants are defined at the top of `app.py` and can be changed.

## Notes for the write-up / documentation
- Database: SQLite (file-based, no server setup needed) — tables: `users`,
  `trips`, `bookings`, `notifications` (see `schema.sql` for an ERD-ready
  schema).
- "Live map" uses simulated GPS (server-side interpolation between start and
  end coordinates based on elapsed progress) rather than a real GPS device —
  this is a common, examiner-friendly approach for a school prototype and can
  be swapped for real device coordinates later by updating `trips.progress`
  or `lat`/`lng` from an external feed instead of the simulation thread.
- Demo credentials above are intentionally simple and must not be used for a
  public deployment. The app is a capstone prototype; it has no production
  payment gateway or hardware GPS integration.

## Railway deployment

This project now includes a production `Dockerfile`, a Gunicorn WSGI entry point, Railway persistent-volume support, a `/health` endpoint, and deployment instructions.

Read **[DEPLOY_RAILWAY.md](DEPLOY_RAILWAY.md)** before deploying. Attach a Railway Volume at `/data`; the database and uploaded driver documents are stored there. Set `CARTRACK_SECRET_KEY`, `CARTRACK_COOKIE_SECURE=1`, and private replacement passwords for the bundled demo accounts before exposing the app publicly.

The deployment intentionally runs one Gunicorn worker and one tracker thread. Do not scale this SQLite configuration to multiple replicas.
