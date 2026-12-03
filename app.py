"""
CarTrack
----------------------------
Login (User / Admin) -> Schedule of Trips (live map + ETA) -> Bookings
(fare KM-A to KM-B) -> Notifications (delay status)

Run:
    pip install -r requirements.txt
    python app.py
Then open http://127.0.0.1:5000
"""
import math
import threading
import time
import json
import os
import hmac
import secrets
from urllib.request import urlopen
from urllib.parse import quote
from datetime import date, datetime, timedelta, timezone
from functools import wraps

from flask import Flask, abort, render_template, request, redirect, url_for, session, flash, jsonify, send_from_directory
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

from database import DATA_DIR, get_db, init_db

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.environ.get("CARTRACK_SECRET_KEY") or secrets.token_hex(32),
    DEBUG=os.environ.get("CARTRACK_DEBUG", "").strip().lower() in {"1", "true", "yes"},
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("CARTRACK_COOKIE_SECURE", "").strip().lower() in {"1", "true", "yes"},
)
app.config["DRIVER_LICENCE_UPLOAD_FOLDER"] = os.path.join(DATA_DIR, "uploads", "driver_licences")
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024

# ---- Fare settings ----
BASE_FARE = 15.0       # ₱ flag-down amount
RATE_PER_KM = 2.50     # ₱ per kilometer
SEAT_COUNT = 14
DRIVER_SEAT = 1
PASSENGER_SEATS = tuple(range(DRIVER_SEAT + 1, SEAT_COUNT + 1))
SEAT_POSITIONS = [
    (72.1, 24.6), (74.0, 43.5), (74.0, 60.0),
    (56.8, 22.2), (56.8, 38.4), (56.9, 53.5),
    (41.7, 23.0), (41.7, 37.5), (41.7, 50.9), (41.7, 64.1),
    (26.6, 22.9), (26.7, 37.5), (26.7, 50.8), (26.9, 64.2),
]
CANCELLATION_WINDOW_MINUTES = 30
PAYMENT_METHODS = ("Cash", "GCash", "PayPal", "Bank Transfer")
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 128

# ---- Simulation settings ----
PROGRESS_STEP = 3       # % progress added per tick for a Departed trip
TICK_SECONDS = 4        # how often the background thread updates positions


def issue_csrf_token():
    token = session.get("_csrf_token")
    if token is None:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


def password_is_valid(password):
    return MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH


@app.context_processor
def inject_csrf_token():
    return {"csrf_token": issue_csrf_token}


@app.before_request
def protect_post_requests():
    if request.method != "POST":
        return

    expected = session.get("_csrf_token")
    submitted = request.form.get("csrf_token", "")
    try:
        valid = bool(expected and submitted and hmac.compare_digest(expected, submitted))
    except (TypeError, UnicodeEncodeError):
        valid = False
    if not valid:
        abort(400, description="The form security token is missing or expired. Reload the page and try again.")


# ---------------------------------------------------------------------------
# Auth helpers
# ---------------------------------------------------------------------------
def login_required(role=None):
    def decorator(f):
        @wraps(f)
        def wrapped(*args, **kwargs):
            if "user_id" not in session:
                flash("Please log in first.", "warning")
                return redirect(url_for("login"))
            if role and session.get("role") != role:
                flash("You are not authorized to view that page.", "danger")
                return redirect(url_for("index"))
            return f(*args, **kwargs)
        return wrapped
    return decorator


def haversine_km(lat1, lng1, lat2, lng2):
    radius = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lng = math.radians(lng2 - lng1)
    value = (math.sin(delta_phi / 2) ** 2
             + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lng / 2) ** 2)
    return 2 * radius * math.asin(min(1.0, math.sqrt(value)))


def calc_fare(km_from, km_to):
    distance = max(0, km_to - km_from)
    return round(BASE_FARE + distance * RATE_PER_KM, 2)


def trip_departure_passed(trip, ride_date=None, now=None):
    """Return whether a scheduled departure has passed on the requested date."""
    try:
        departure_time = datetime.strptime(trip["departure_time"], "%I:%M %p").time()
        if ride_date is None:
            departure_date = datetime.now().date()
        elif isinstance(ride_date, datetime):
            departure_date = ride_date.date()
        elif isinstance(ride_date, date):
            departure_date = ride_date
        else:
            departure_date = date.fromisoformat(str(ride_date))
    except (TypeError, ValueError):
        return True
    departure = datetime.combine(departure_date, departure_time)
    return (now or datetime.now()) >= departure


def booking_cancellation_available(booking, now=None, local_now=None):
    if booking["status"] != "Pending" or booking["trip_status"] in ("Departed", "Arrived", "Cancelled"):
        return False

    try:
        booked_at_value = booking["booked_at"]
        booked_at = booked_at_value if isinstance(booked_at_value, datetime) else datetime.fromisoformat(str(booked_at_value))
    except (TypeError, ValueError):
        return False

    if booked_at.tzinfo is None:
        booked_at = booked_at.replace(tzinfo=timezone.utc)
    current_time = now or datetime.now(timezone.utc)
    if current_time.tzinfo is None:
        current_time = current_time.replace(tzinfo=timezone.utc)
    minutes_since_booking = (current_time - booked_at).total_seconds() / 60
    if not 0 <= minutes_since_booking < CANCELLATION_WINDOW_MINUTES:
        return False

    return not trip_departure_passed(
        booking,
        booking["ride_date"],
        local_now or datetime.now(),
    )


def compute_eta_minutes(trip):
    """Rough ETA in minutes remaining, based on progress + any delay."""
    total_minutes = 60  # fallback if arrival/departure parsing fails
    try:
        dep = datetime.strptime(trip["departure_time"], "%I:%M %p")
        arr = datetime.strptime(trip["arrival_time"], "%I:%M %p")
        duration = (arr - dep).total_seconds() / 60
        if duration < 0:
            duration += 24 * 60
        total_minutes = max(1, duration)
    except (TypeError, ValueError):
        pass

    remaining_pct = max(0, 100 - trip["progress"]) / 100
    eta = remaining_pct * total_minutes + (trip["delay_minutes"] or 0)
    return round(eta)


ROUTE_GEOMETRY_CACHE = {}

ROUTE_WAYPOINTS = {
    ("surigao city", "butuan city"): [
        (9.7843, 125.4897), (9.6450, 125.5050), (9.5200, 125.5180),
        (9.3900, 125.5300), (9.2500, 125.5150), (9.1100, 125.5250),
        (8.9475, 125.5406),
    ],
    ("surigao city", "tandag"): [
        (9.7843, 125.4897), (9.6700, 125.5400), (9.5750, 125.6500),
        (9.5200, 125.7600), (9.4400, 125.8500), (9.3500, 125.9600),
        (9.3330, 126.0200), (9.2400, 126.1200), (9.0783, 126.1986),
    ],
    ("tandag", "butuan city"): [
        (9.0783, 126.1986), (9.2200, 126.1100), (9.3330, 126.0200),
        (9.3500, 125.9600), (9.4400, 125.8500), (9.5200, 125.7600),
        (9.5750, 125.6500), (9.6700, 125.5400), (9.7843, 125.4897),
        (9.6450, 125.5050), (9.5200, 125.5180), (9.3900, 125.5300),
        (9.2500, 125.5150), (9.1100, 125.5250), (8.9475, 125.5406),
    ],
    ("madrid", "surigao city"): [
        (9.2630, 125.9630), (9.3330, 126.0200), (9.4400, 125.8500),
        (9.5200, 125.7600), (9.5750, 125.6500), (9.6700, 125.5400),
        (9.7843, 125.4897),
    ],
    ("cantilan", "tandag"): [
        (9.3330, 126.0200), (9.2400, 126.1200), (9.0783, 126.1986),
    ],
}


def route_waypoints(trip):
    from_name = (trip["route_from"] or "").strip().lower()
    to_name = (trip["route_to"] or "").strip().lower()
    points = ROUTE_WAYPOINTS.get((from_name, to_name))
    if points:
        return list(points)

    points = ROUTE_WAYPOINTS.get((to_name, from_name))
    if points:
        return list(reversed(points))

    start = (trip["start_lat"], trip["start_lng"])
    end = (trip["end_lat"], trip["end_lng"])
    if start != (0.0, 0.0) and end != (0.0, 0.0):
        return [start, end]
    return []


def road_route_geometry(trip):
    start = (float(trip["start_lat"]), float(trip["start_lng"]))
    end = (float(trip["end_lat"]), float(trip["end_lng"]))
    if start == (0.0, 0.0) or end == (0.0, 0.0):
        return []

    key = (round(start[0], 6), round(start[1], 6), round(end[0], 6), round(end[1], 6))
    if key in ROUTE_GEOMETRY_CACHE:
        return ROUTE_GEOMETRY_CACHE[key]

    url = (
        f"https://router.project-osrm.org/route/v1/driving/"
        f"{start[1]},{start[0]};{end[1]},{end[0]}"
        f"?overview=full&geometries=geojson&steps=false"
    )
    try:
        with urlopen(url, timeout=8) as response:
            result = json.loads(response.read().decode("utf-8"))
        if result.get("code") == "Ok" and result.get("routes"):
            points = [[float(lat), float(lng)] for lng, lat in
                      result["routes"][0]["geometry"]["coordinates"]]
        else:
            points = []
    except Exception:
        points = []

    ROUTE_GEOMETRY_CACHE[key] = points
    return points


def interpolated_position(trip):
    points = road_route_geometry(trip)
    if len(points) < 2:
        p = min(100, max(0, trip["progress"])) / 100
        lat = trip["start_lat"] + (trip["end_lat"] - trip["start_lat"]) * p
        lng = trip["start_lng"] + (trip["end_lng"] - trip["start_lng"]) * p
        return lat, lng

    segment_distances = []
    total = 0.0
    for (lat1, lng1), (lat2, lng2) in zip(points, points[1:]):
        segment = haversine_km(lat1, lng1, lat2, lng2)
        segment_distances.append(segment)
        total += segment
    if total == 0:
        return points[0]

    target = min(1.0, max(0.0, trip["progress"] / 100)) * total
    travelled = 0.0
    for index, segment in enumerate(segment_distances):
        if travelled + segment >= target:
            ratio = 0 if segment == 0 else (target - travelled) / segment
            lat1, lng1 = points[index]
            lat2, lng2 = points[index + 1]
            return lat1 + (lat2 - lat1) * ratio, lng1 + (lng2 - lng1) * ratio
        travelled += segment
    return points[-1]


def live_trip_data(trips):
    data = []
    for t in trips:
        lat, lng = interpolated_position(t)
        data.append({
            "id": t["id"], "vehicle_type": t["vehicle_type"],
            "plate_number": t["plate_number"], "route_from": t["route_from"],
            "route_to": t["route_to"], "status": t["status"],
            "delay_minutes": t["delay_minutes"], "progress": t["progress"],
            "eta_minutes": compute_eta_minutes(t),
            "booking_closed": trip_departure_passed(t),
            "lat": lat, "lng": lng, "start_lat": t["start_lat"],
            "start_lng": t["start_lng"], "end_lat": t["end_lat"],
            "route_points": road_route_geometry(t),
            "end_lng": t["end_lng"], "driver_name": t["driver_name"],
            "driver_contact_number": t["driver_contact_number"] if "driver_contact_number" in t.keys() else "",
            "duty_status": t["duty_status"], "incident_status": t["incident_status"],
        })
    return data


# ---------------------------------------------------------------------------
# Background "live" simulation thread
# Moves any trip whose status = 'Departed' a little further along its route
# every few seconds, so the map marker + ETA update without a real GPS feed.
# ---------------------------------------------------------------------------
def simulate_trips():
    while True:
        time.sleep(TICK_SECONDS)
        conn = None
        try:
            conn = get_db()
            trips = conn.execute("SELECT * FROM trips WHERE status = 'Departed'").fetchall()
            for t in trips:
                new_progress = min(100, t["progress"] + PROGRESS_STEP)
                new_status = "Arrived" if new_progress >= 100 else "Departed"
                if new_status == "Arrived":
                    arrival_timestamp = datetime.now().strftime("%Y-%m-%d %I:%M:%S %p")
                    conn.execute(
                        """UPDATE trips SET progress = ?, status = ?, terminal_arrival_at = ?,
                           duty_status = 'OFF DUTY' WHERE id = ?""",
                        (new_progress, new_status, arrival_timestamp, t["id"]),
                    )
                else:
                    conn.execute(
                        "UPDATE trips SET progress = ?, status = ? WHERE id = ?",
                        (new_progress, new_status, t["id"]),
                    )
                if new_status == "Arrived":
                    bookings = conn.execute(
                        "SELECT * FROM bookings WHERE trip_id = ? AND status = 'Confirmed'",
                        (t["id"],),
                    ).fetchall()
                    for b in bookings:
                        conn.execute(
                            "INSERT INTO notifications (user_id, booking_id, message) VALUES (?,?,?)",
                            (b["user_id"], b["id"],
                             f"Your {t['vehicle_type']} ({t['plate_number']}) has arrived at {t['route_to']}."),
                        )
            conn.commit()
        except Exception:
            app.logger.exception("Live-tracking simulation iteration failed")
            if conn is not None:
                conn.rollback()
        finally:
            if conn is not None:
                conn.close()


_tracking_thread = None
_tracking_thread_lock = threading.Lock()


def start_tracking_simulation():
    """Start one live-tracking thread in the single Gunicorn worker."""
    global _tracking_thread
    with _tracking_thread_lock:
        if _tracking_thread is not None and _tracking_thread.is_alive():
            return False
        _tracking_thread = threading.Thread(
            target=simulate_trips,
            name="cartrack-live-simulation",
            daemon=True,
        )
        _tracking_thread.start()
        return True


# ---------------------------------------------------------------------------
# Public / auth routes
# ---------------------------------------------------------------------------
@app.get("/health")
def health():
    return jsonify({"status": "ok"}), 200


@app.route("/")
def index():
    if "user_id" in session:
        destinations = {
            "admin": "admin_dashboard",
            "driver": "driver_dashboard",
            "user": "schedule",
        }
        return redirect(url_for(destinations[session["role"]]))
    return redirect(url_for("login"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form["username"].strip()
        password = request.form["password"]
        conn = get_db()
        user = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        driver = conn.execute("SELECT * FROM drivers WHERE username = ?", (username,)).fetchone()
        conn.close()

        if user and check_password_hash(user["password"], password):
            session.clear()
            session["user_id"] = user["id"]
            session["full_name"] = user["full_name"]
            session["role"] = user["role"]
            flash(f"Welcome back, {user['full_name']}!", "success")
            destination = "admin_dashboard" if user["role"] == "admin" else "schedule"
            return redirect(url_for(destination))
        if driver and check_password_hash(driver["password"], password):
            approval_status = driver["approval_status"] if "approval_status" in driver.keys() else "approved"
            if approval_status == "pending":
                conn.close()
                flash("Your driver account is awaiting administrator approval.", "warning")
                return render_template("login.html")
            if approval_status == "rejected":
                conn.close()
                flash("Your driver registration was not approved.", "danger")
                return render_template("login.html")
            session.clear()
            session["user_id"] = driver["id"]
            session["full_name"] = driver["full_name"]
            session["role"] = "driver"
            session["driver_name"] = driver["full_name"]
            flash(f"Welcome, Driver {driver['full_name']}!", "success")
            return redirect(url_for("driver_dashboard"))
        flash("Invalid username or password.", "danger")
    return render_template("login.html")


@app.route("/signup")
def signup():
    return render_template("signup.html")


@app.route("/register", methods=["GET", "POST"])
def register():
    """Self-registration for passenger (user) accounts only."""
    if request.method == "POST":
        username = request.form["username"].strip()
        full_name = request.form["full_name"].strip()
        contact_number = request.form["contact_number"].strip()
        email = request.form["email"].strip().lower()
        password = request.form["password"]

        if not password_is_valid(password):
            flash(f"Password must be between {MIN_PASSWORD_LENGTH} and {MAX_PASSWORD_LENGTH} characters.", "danger")
            return render_template("register.html")
        if not email or "@" not in email or "." not in email.rsplit("@", 1)[-1]:
            flash("A valid email address is required.", "danger")
            return render_template("register.html")

        conn = get_db()
        existing_user = conn.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
        existing_driver = conn.execute("SELECT id FROM drivers WHERE username = ?", (username,)).fetchone()
        existing_email = conn.execute("SELECT id FROM users WHERE LOWER(email) = ?", (email,)).fetchone()
        if existing_user or existing_driver:
            flash("Username already taken.", "danger")
        elif existing_email:
            flash("Email address already registered.", "danger")
        else:
            conn.execute(
                "INSERT INTO users (username, password, full_name, contact_number, email, role) VALUES (?,?,?,?,?, 'user')",
                (username, generate_password_hash(password), full_name, contact_number, email),
            )
            conn.commit()
            flash("Account created. Please log in.", "success")
            conn.close()
            return redirect(url_for("login"))
        conn.close()
    return render_template("register.html")


@app.route("/register-driver", methods=["GET", "POST"])
def register_driver():
    """Self-registration for driver accounts."""
    if request.method == "POST":
        username = request.form["username"].strip()
        full_name = request.form["full_name"].strip()
        contact_number = request.form["contact_number"].strip()
        email = request.form["email"].strip().lower()
        driver_id_number = ""
        password = request.form["password"]
        if not password_is_valid(password):
            flash(f"Password must be between {MIN_PASSWORD_LENGTH} and {MAX_PASSWORD_LENGTH} characters.", "danger")
            return render_template("register_driver.html")
        if not email or "@" not in email or "." not in email.rsplit("@", 1)[-1]:
            flash("A valid email address is required.", "danger")
            return render_template("register_driver.html")

        licence_file = request.files.get("licence_file")
        biodata_file = request.files.get("biodata_file")

        if not licence_file or not licence_file.filename:
            flash("A driver's licence file is required.", "danger")
            return render_template("register_driver.html")

        allowed_extensions = {"jpg", "jpeg", "png", "pdf"}
        licence_extension = licence_file.filename.rsplit(".", 1)[-1].lower() if "." in licence_file.filename else ""
        if licence_extension not in allowed_extensions:
            flash("Licence must be a JPG, PNG, or PDF file.", "danger")
            return render_template("register_driver.html")

        if not biodata_file or not biodata_file.filename:
            flash("A biodata file is required.", "danger")
            return render_template("register_driver.html")

        biodata_extension = biodata_file.filename.rsplit(".", 1)[-1].lower() if "." in biodata_file.filename else ""
        if biodata_extension not in allowed_extensions:
            flash("Biodata must be a JPG, PNG, or PDF file.", "danger")
            return render_template("register_driver.html")

        conn = get_db()
        existing_user = conn.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
        existing_driver = conn.execute("SELECT id FROM drivers WHERE username = ?", (username,)).fetchone()
        existing_email = conn.execute("SELECT id FROM drivers WHERE LOWER(email) = ?", (email,)).fetchone()
        passenger_email = conn.execute("SELECT id FROM users WHERE LOWER(email) = ?", (email,)).fetchone()
        if passenger_email:
            existing_email = passenger_email
        if existing_user or existing_driver:
            flash("Username already taken.", "danger")
        elif existing_email:
            flash("Email address already registered.", "danger")
        else:
            upload_folder = app.config["DRIVER_LICENCE_UPLOAD_FOLDER"]
            os.makedirs(upload_folder, exist_ok=True)
            timestamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
            stored_name = secure_filename(f"{username}_{timestamp}.{licence_extension}")
            biodata_name = secure_filename(f"{username}_{timestamp}_biodata.{biodata_extension}")
            licence_file.save(os.path.join(upload_folder, stored_name))
            biodata_file.save(os.path.join(upload_folder, biodata_name))

            conn.execute(
                """INSERT INTO drivers
                   (username, password, full_name, contact_number, email, driver_id_number, licence_file, biodata_file, approval_status)
                   VALUES (?,?,?,?,?,?,?,?, 'pending')""",
                (username, generate_password_hash(password), full_name, contact_number, email, driver_id_number, stored_name, biodata_name),
            )
            conn.commit()
            flash("Registration submitted. An administrator must approve your account before you can log in.", "success")
            conn.close()
            return redirect(url_for("login"))
        conn.close()
    return render_template("register_driver.html")


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    flash("You have been logged out.", "info")
    return redirect(url_for("login"))


# ---------------------------------------------------------------------------
# USER: Schedule of Trips (with live map + ETA)
# ---------------------------------------------------------------------------
@app.route("/schedule")
@login_required(role="user")
def schedule():
    conn = get_db()
    trips = conn.execute(
        "SELECT * FROM trips WHERE status != 'Cancelled' ORDER BY departure_time"
    ).fetchall()
    rated_drivers = conn.execute(
        """SELECT driver_name, AVG(rating) AS average_rating, COUNT(*) AS rating_count
           FROM driver_ratings
           WHERE TRIM(driver_name) != ''
           GROUP BY driver_name
           ORDER BY average_rating DESC, rating_count DESC, driver_name COLLATE NOCASE
           LIMIT 5"""
    ).fetchall()
    conn.close()

    trip_list = []
    for t in trips:
        lat, lng = interpolated_position(t)
        trip_list.append({
            **dict(t),
            "eta_minutes": compute_eta_minutes(t),
            "booking_closed": trip_departure_passed(t),
            "live_lat": lat,
            "live_lng": lng,
        })
    top_drivers = [
        {
            **dict(driver),
            "stars": max(1, min(5, int(driver["average_rating"] + 0.5))),
        }
        for driver in rated_drivers
    ]
    return render_template("schedule.html", trips=trip_list, top_drivers=top_drivers)


@app.route("/driver")
@login_required(role="driver")
def driver_dashboard():
    conn = get_db()
    trips = conn.execute(
        "SELECT * FROM trips WHERE driver_name = ? ORDER BY departure_time",
        (session["driver_name"],),
    ).fetchall()
    bookings = conn.execute(
        """SELECT b.*, u.full_name, u.username, u.contact_number, t.vehicle_type, t.plate_number,
                  t.route_from, t.route_to, t.departure_time, t.arrival_time,
                  t.status AS trip_status
           FROM bookings b JOIN users u ON b.user_id = u.id
           JOIN trips t ON b.trip_id = t.id
           WHERE t.driver_name = ? AND b.status IN ('Pending','Confirmed')
           ORDER BY t.departure_time, b.seat_no""",
        (session["driver_name"],),
    ).fetchall()
    rating_summary = conn.execute(
        """SELECT COUNT(*) AS rating_count, AVG(rating) AS average_rating
           FROM driver_ratings WHERE driver_name = ?""",
        (session["driver_name"],),
    ).fetchone()
    recent_feedback = conn.execute(
        """SELECT dr.rating, dr.feedback, dr.created_at, u.full_name
           FROM driver_ratings dr JOIN users u ON u.id = dr.user_id
           WHERE dr.driver_name = ? ORDER BY dr.created_at DESC LIMIT 10""",
        (session["driver_name"],),
    ).fetchall()
    conn.close()
    return render_template(
        "driver_dashboard.html",
        trips=trips,
        bookings=bookings,
        rating_summary=rating_summary,
        recent_feedback=recent_feedback,
    )


@app.route("/api/trips/live")
@login_required(role="user")
def api_trips_live():
    """Polled by the JS map every few seconds for live marker + ETA updates."""
    conn = get_db()
    trips = conn.execute("SELECT * FROM trips WHERE status != 'Cancelled'").fetchall()
    conn.close()

    return jsonify(live_trip_data(trips))


@app.route("/api/admin/trips/live")
@login_required(role="admin")
def api_admin_trips_live():
    conn = get_db()
    trips = conn.execute("SELECT * FROM trips WHERE status != 'Cancelled'").fetchall()
    conn.close()
    return jsonify(live_trip_data(trips))


# ---------------------------------------------------------------------------
# USER: Bookings (fare KM-A to KM-B)
# ---------------------------------------------------------------------------
@app.route("/bookings")
@login_required(role="user")
def bookings():
    conn = get_db()
    my_bookings = conn.execute(
        """SELECT b.*, t.vehicle_type, t.plate_number, t.route_from, t.route_to,
              t.departure_time, t.status AS trip_status, t.delay_minutes,
              t.driver_name, t.driver_contact_number,
                  dr.rating AS existing_rating, dr.feedback AS existing_feedback
           FROM bookings b JOIN trips t ON b.trip_id = t.id
           LEFT JOIN driver_ratings dr ON dr.booking_id = b.id
           WHERE b.user_id = ? ORDER BY b.booked_at DESC""",
        (session["user_id"],),
    ).fetchall()
    conn.close()
    return render_template("bookings.html", bookings=my_bookings)


@app.route("/book/<int:trip_id>", methods=["GET", "POST"])
@login_required(role="user")
def book_trip(trip_id):
    conn = get_db()
    trip = conn.execute("SELECT * FROM trips WHERE id = ?", (trip_id,)).fetchone()
    occupied_seats = set()
    if not trip:
        conn.close()
        flash("Trip not found.", "danger")
        return redirect(url_for("schedule"))

    if trip["status"] in ("Departed", "Arrived", "Cancelled"):
        conn.close()
        flash("This trip is no longer available for booking.", "danger")
        return redirect(url_for("schedule"))

    if request.method == "POST":
        if trip["status"] in ("Departed", "Arrived", "Cancelled"):
            conn.close()
            flash("This trip is no longer available for booking.", "danger")
            return redirect(url_for("schedule"))
        ride_date = request.form.get("ride_date", "").strip()
        try:
            parsed_ride_date = datetime.strptime(ride_date, "%Y-%m-%d").date()
        except ValueError:
            conn.close()
            flash("Choose a valid ride date.", "danger")
            return redirect(url_for("book_trip", trip_id=trip_id))
        if parsed_ride_date < datetime.now().date():
            conn.close()
            flash("Ride date cannot be in the past.", "danger")
            return redirect(url_for("book_trip", trip_id=trip_id))
        if trip_departure_passed(trip, parsed_ride_date):
            conn.close()
            flash("The scheduled departure for the chosen date has already passed.", "danger")
            return redirect(url_for("book_trip", trip_id=trip_id))

        boarding_point = request.form.get("boarding_point", "").strip()
        dropoff_point = request.form.get("dropoff_point", "").strip()
        try:
            boarding_lat = float(request.form["boarding_lat"])
            boarding_lng = float(request.form["boarding_lng"])
            dropoff_lat = float(request.form["dropoff_lat"])
            dropoff_lng = float(request.form["dropoff_lng"])
        except (KeyError, TypeError, ValueError):
            conn.close()
            flash("Pin both your boarding point and drop-off point on the map.", "danger")
            return redirect(url_for("book_trip", trip_id=trip_id))

        if not boarding_point or not dropoff_point:
            conn.close()
            flash("Pin both your boarding point and drop-off point on the map.", "danger")
            return redirect(url_for("book_trip", trip_id=trip_id))

        km_from = 0.0
        try:
            osrm_url = (
                f"https://router.project-osrm.org/route/v1/driving/"
                f"{boarding_lng},{boarding_lat};{dropoff_lng},{dropoff_lat}"
                f"?overview=false&steps=false"
            )
            with urlopen(osrm_url, timeout=8) as response:
                osrm_result = json.loads(response.read().decode("utf-8"))
            if osrm_result.get("code") == "Ok" and osrm_result.get("routes"):
                km_to = float(osrm_result["routes"][0]["distance"] / 1000)
            else:
                km_to = haversine_km(boarding_lat, boarding_lng, dropoff_lat, dropoff_lng)
        except Exception:
            km_to = haversine_km(boarding_lat, boarding_lng, dropoff_lat, dropoff_lng)
        if km_to <= 0:
            conn.close()
            flash("Choose two different boarding and drop-off points.", "danger")
            return redirect(url_for("book_trip", trip_id=trip_id))

        fare = calc_fare(km_from, km_to)
        raw_seat_numbers = request.form.getlist("seat_nos")
        if not raw_seat_numbers and request.form.get("seat_no"):
            raw_seat_numbers = [request.form["seat_no"]]
        try:
            seat_numbers = [int(value) for value in raw_seat_numbers]
        except ValueError:
            conn.close()
            flash("Choose available passenger seats. The driver's seat is not available.", "danger")
            return redirect(url_for("book_trip", trip_id=trip_id))

        if (
            not seat_numbers
            or len(set(seat_numbers)) != len(seat_numbers)
            or any(seat_no not in PASSENGER_SEATS for seat_no in seat_numbers)
        ):
            conn.close()
            flash("Choose one or more unique, available passenger seats.", "danger")
            return redirect(url_for("book_trip", trip_id=trip_id))

        payment_method = request.form.get("payment_method", "Cash").strip()
        if payment_method not in PAYMENT_METHODS:
            conn.close()
            flash("Please choose a valid mode of payment.", "danger")
            return redirect(url_for("book_trip", trip_id=trip_id))

        payment_reference = request.form.get("payment_reference", "").strip() or None
        payment_status = "Pay at Boarding" if payment_method == "Cash" else "Pending Verification"

        conn.execute("BEGIN IMMEDIATE")
        current_trip = conn.execute("SELECT * FROM trips WHERE id = ?", (trip_id,)).fetchone()
        if (
            not current_trip
            or current_trip["status"] in ("Departed", "Arrived", "Cancelled")
            or trip_departure_passed(current_trip, parsed_ride_date)
        ):
            conn.rollback()
            conn.close()
            flash("This trip is no longer available for booking.", "danger")
            return redirect(url_for("schedule"))

        seat_placeholders = ",".join("?" for _ in seat_numbers)
        occupied = conn.execute(
            f"""SELECT seat_no FROM bookings
                WHERE trip_id = ? AND seat_no IN ({seat_placeholders})
                  AND status IN ('Pending','Confirmed')""",
            (trip_id, *seat_numbers),
        ).fetchall()
        if occupied:
            conn.rollback()
            conn.close()
            flash("One or more selected seats were just booked. Please choose available seats again.", "danger")
            return redirect(url_for("book_trip", trip_id=trip_id))

        admin = conn.execute("SELECT id FROM users WHERE role = 'admin' ORDER BY id LIMIT 1").fetchone()
        booking_ids = []
        for seat_no in sorted(seat_numbers):
            cur = conn.execute(
                """INSERT INTO bookings
                   (user_id, trip_id, km_from, km_to, ride_date, boarding_point, dropoff_point,
                    boarding_lat, boarding_lng, dropoff_lat, dropoff_lng,
                    fare, seat_no, payment_method, payment_status, payment_reference, status)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (session["user_id"], trip_id, km_from, km_to, ride_date, boarding_point, dropoff_point,
                 boarding_lat, boarding_lng, dropoff_lat, dropoff_lng, fare, seat_no,
                 payment_method, payment_status, payment_reference, "Pending"),
            )
            booking_id = cur.lastrowid
            booking_ids.append(booking_id)
            conn.execute(
                "INSERT INTO notifications (user_id, booking_id, message) VALUES (?,?,?)",
                (session["user_id"], booking_id,
                 f"Booking submitted: {trip['vehicle_type']} {trip['route_from']} -> {trip['route_to']} "
                 f"({boarding_point} -> {dropoff_point}), fare PHP {fare:.2f}, seat #{seat_no}, "
                 f"payment: {payment_method} ({payment_status})."),
            )
            if admin:
                conn.execute(
                    "INSERT INTO notifications (user_id, booking_id, message) VALUES (?,?,?)",
                    (admin["id"], booking_id,
                     f"NEW PENDING BOOKING: {trip['route_from']} -> {trip['route_to']}, "
                     f"booking #{booking_id}, seat #{seat_no}, fare PHP {fare:.2f}. Awaiting driver confirmation."),
                )
        conn.commit()
        conn.close()
        total_fare = fare * len(seat_numbers)
        selected_seats = ", ".join(str(seat_no) for seat_no in sorted(seat_numbers))
        seat_label = "seat" if len(seat_numbers) == 1 else "seats"
        flash(
            f"Booking request submitted for {len(seat_numbers)} {seat_label} (#{selected_seats}). "
            "Awaiting driver confirmation. "
            f"Total fare: PHP {total_fare:.2f}.",
            "success",
        )
        if len(booking_ids) == 1:
            return redirect(url_for("booking_receipt", booking_id=booking_ids[0]))
        return redirect(url_for("bookings"))

    occupied_seats = {
        row["seat_no"]
        for row in conn.execute(
            "SELECT seat_no FROM bookings WHERE trip_id = ? AND status IN ('Pending','Confirmed') AND seat_no IS NOT NULL",
            (trip_id,),
        ).fetchall()
    }
    conn.close()
    return render_template(
        "book_trip.html",
        trip=trip,
        base_fare=BASE_FARE,
        rate_per_km=RATE_PER_KM,
        seat_count=SEAT_COUNT,
        driver_seat=DRIVER_SEAT,
        passenger_seats=PASSENGER_SEATS,
        seat_positions=SEAT_POSITIONS,
        occupied_seats=occupied_seats,
    )


@app.route("/booking/<int:booking_id>/receipt")
@login_required(role="user")
def booking_receipt(booking_id):
    conn = get_db()
    booking = conn.execute(
        """SELECT b.*, u.full_name, t.vehicle_type, t.plate_number, t.route_from,
                  t.route_to, t.departure_time, t.arrival_time, t.driver_name,
                  t.driver_contact_number
           FROM bookings b JOIN users u ON b.user_id = u.id
           JOIN trips t ON b.trip_id = t.id
           WHERE b.id = ? AND b.user_id = ?""",
        (booking_id, session["user_id"]),
    ).fetchone()
    conn.close()
    if not booking:
        flash("Booking receipt not found.", "danger")
        return redirect(url_for("bookings"))
    return render_template("booking_receipt.html", booking=booking)


@app.route("/bookings/<int:booking_id>/rate", methods=["POST"])
@login_required(role="user")
def rate_driver(booking_id):
    rating = request.form.get("rating", "")
    feedback = request.form.get("feedback", "").strip()

    try:
        rating = int(rating)
    except (TypeError, ValueError):
        rating = 0

    if rating not in range(1, 6):
        flash("Please select a rating from 1 to 5 stars.", "danger")
        return redirect(url_for("bookings"))

    conn = get_db()
    booking = conn.execute(
        """SELECT b.*, t.status AS trip_status, t.driver_name
           FROM bookings b JOIN trips t ON b.trip_id = t.id
           WHERE b.id = ? AND b.user_id = ? AND b.status = 'Confirmed'""",
        (booking_id, session["user_id"]),
    ).fetchone()
    if not booking:
        conn.close()
        flash("Only confirmed bookings can be rated.", "warning")
        return redirect(url_for("bookings"))
    if booking["trip_status"] != "Arrived":
        conn.close()
        flash("You can rate the driver after the ride has arrived.", "warning")
        return redirect(url_for("bookings"))

    existing = conn.execute(
        "SELECT id FROM driver_ratings WHERE booking_id = ?",
        (booking_id,),
    ).fetchone()
    if existing:
        conn.close()
        flash("This booking has already been rated.", "warning")
        return redirect(url_for("bookings"))

    conn.execute(
        """INSERT INTO driver_ratings
           (booking_id, user_id, driver_name, rating, feedback)
           VALUES (?,?,?,?,?)""",
        (booking_id, session["user_id"], booking["driver_name"], rating, feedback or None),
    )
    conn.commit()
    conn.close()
    flash("Thank you. Your driver rating and feedback were submitted.", "success")
    return redirect(url_for("bookings"))


@app.route("/bookings/<int:booking_id>/cancel", methods=["POST"])
@login_required(role="user")
def cancel_booking(booking_id):
    conn = get_db()
    booking = conn.execute(
        """SELECT b.*, t.departure_time, t.status AS trip_status, t.route_from, t.route_to
           FROM bookings b JOIN trips t ON b.trip_id = t.id
           WHERE b.id = ? AND b.user_id = ?""",
        (booking_id, session["user_id"]),
    ).fetchone()
    if booking and booking["status"] == "Pending":
        if not booking_cancellation_available(booking):
            conn.close()
            flash(
                f"Pending bookings can be cancelled within {CANCELLATION_WINDOW_MINUTES} minutes after booking and only before departure.",
                "warning",
            )
            return redirect(url_for("bookings"))
        conn.execute("UPDATE bookings SET status = 'Cancelled' WHERE id = ?", (booking_id,))
        conn.execute(
            "INSERT INTO notifications (user_id, booking_id, message) VALUES (?,?,?)",
            (session["user_id"], booking_id, "Your booking has been cancelled."),
        )
        conn.commit()
        flash("Booking cancelled.", "info")
    elif booking and booking["status"] == "Confirmed":
        conn.close()
        flash("Confirmed bookings can no longer be cancelled.", "warning")
        return redirect(url_for("bookings"))
    conn.close()
    return redirect(url_for("bookings"))


# ---------------------------------------------------------------------------
# USER: Notifications
# ---------------------------------------------------------------------------
@app.route("/notifications")
@login_required(role="user")
def notifications():
    conn = get_db()
    notifs = conn.execute(
        "SELECT * FROM notifications WHERE user_id = ? ORDER BY created_at DESC",
        (session["user_id"],),
    ).fetchall()
    conn.execute("UPDATE notifications SET is_read = 1 WHERE user_id = ?", (session["user_id"],))
    conn.commit()

    # Live status per active booking, so the page always reflects current delay info
    active = conn.execute(
        """SELECT b.id AS booking_id, b.boarding_lat, b.boarding_lng, b.ride_date,
                  t.id AS trip_id, t.route_from, t.route_to, t.vehicle_type,
                  t.status AS trip_status, t.delay_minutes, t.progress,
                  t.start_lat, t.start_lng, t.end_lat, t.end_lng,
                  t.driver_name, t.plate_number
           FROM bookings b JOIN trips t ON b.trip_id = t.id
           WHERE b.user_id = ? AND b.status = 'Confirmed'""",
        (session["user_id"],),
    ).fetchall()
    active_updates = []
    for booking in active:
        item = dict(booking)
        trip_status = booking["trip_status"]

        if trip_status == "Arrived":
            eta_minutes = 0
            approach_text = "Your driver has arrived at your ride location."
        elif trip_status == "Departed":
            if booking["boarding_lat"] is not None and booking["boarding_lng"] is not None:
                trip = conn.execute("SELECT * FROM trips WHERE id = ?", (booking["trip_id"],)).fetchone()
                if trip:
                    vehicle_lat, vehicle_lng = interpolated_position(trip)
                    distance_km = haversine_km(
                        vehicle_lat,
                        vehicle_lng,
                        float(booking["boarding_lat"]),
                        float(booking["boarding_lng"]),
                    )
                    eta_minutes = max(1, round(distance_km / 40 * 60))
                    approach_text = f"Driver is approximately {eta_minutes} minutes away from your exact boarding point."
                else:
                    eta_minutes = 10
                    approach_text = "Driver is approximately 10 minutes away from your boarding point."
            else:
                eta_minutes = 10
                approach_text = "Driver is approaching. Your exact boarding point has not been pinned."
        elif trip_status == "Delayed":
            eta_minutes = 15 + (booking["delay_minutes"] or 0)
            approach_text = f"Driver update: delayed by {booking['delay_minutes']} minutes."
        elif trip_status == "On Time":
            eta_minutes = 30
            approach_text = "The trip is on schedule. The driver will update when departing."
        else:
            eta_minutes = None
            approach_text = "Waiting for the driver to update the trip."

        item["eta_minutes"] = eta_minutes
        item["approach_text"] = approach_text
        item["progress"] = min(100, max(0, booking["progress"] or 0))
        active_updates.append(item)

    conn.close()
    return render_template("notifications.html", notifications=notifs, active=active_updates)


# ---------------------------------------------------------------------------
# ADMIN
# ---------------------------------------------------------------------------
@app.route("/admin")
@login_required(role="admin")
def admin_dashboard():
    status_filter = request.args.get("status", "All")
    valid_statuses = ("On Time", "Delayed", "Departed", "Arrived", "Cancelled")
    conn = get_db()
    if status_filter in valid_statuses:
        trips = conn.execute(
            "SELECT * FROM trips WHERE status = ? ORDER BY departure_time", (status_filter,)
        ).fetchall()
    else:
        status_filter = "All"
        trips = conn.execute("SELECT * FROM trips ORDER BY departure_time").fetchall()
    counts = {
        "trips": conn.execute("SELECT COUNT(*) c FROM trips").fetchone()["c"],
        "bookings": conn.execute("SELECT COUNT(*) c FROM bookings WHERE status='Confirmed'").fetchone()["c"],
        "users": conn.execute("SELECT COUNT(*) c FROM users WHERE role='user'").fetchone()["c"],
        "delayed": conn.execute("SELECT COUNT(*) c FROM trips WHERE status='Delayed'").fetchone()["c"],
        "on_duty": conn.execute("SELECT COUNT(*) c FROM trips WHERE duty_status='ON DUTY'").fetchone()["c"],
        "incidents": conn.execute("SELECT COUNT(*) c FROM trips WHERE incident_status != 'Normal'").fetchone()["c"],
    }
    pending_drivers = conn.execute(
        """SELECT id, username, full_name, contact_number, email, licence_file, biodata_file, created_at
           FROM drivers WHERE approval_status = 'pending'
           ORDER BY created_at DESC"""
    ).fetchall()
    conn.close()
    return render_template(
        "admin_dashboard.html", trips=trips, counts=counts,
        status_filter=status_filter, trip_statuses=valid_statuses,
        pending_drivers=pending_drivers,
    )


@app.route("/admin/drivers/<int:driver_id>/licence")
@login_required(role="admin")
def admin_driver_licence(driver_id):
    conn = get_db()
    driver = conn.execute("SELECT licence_file FROM drivers WHERE id = ?", (driver_id,)).fetchone()
    conn.close()
    if not driver or not driver["licence_file"]:
        flash("Driver licence file not found.", "danger")
        return redirect(url_for("admin_dashboard"))
    return send_from_directory(app.config["DRIVER_LICENCE_UPLOAD_FOLDER"], driver["licence_file"])


@app.route("/admin/drivers/<int:driver_id>/biodata")
@login_required(role="admin")
def admin_driver_biodata(driver_id):
    conn = get_db()
    driver = conn.execute("SELECT biodata_file FROM drivers WHERE id = ?", (driver_id,)).fetchone()
    conn.close()
    if not driver or not driver["biodata_file"]:
        flash("Driver biodata file not found.", "danger")
        return redirect(url_for("admin_dashboard"))
    return send_from_directory(app.config["DRIVER_LICENCE_UPLOAD_FOLDER"], driver["biodata_file"])


@app.route("/admin/drivers/<int:driver_id>/<decision>", methods=["POST"])
@login_required(role="admin")
def admin_driver_decision(driver_id, decision):
    if decision not in ("approve", "reject"):
        flash("Invalid driver decision.", "danger")
        return redirect(url_for("admin_dashboard"))

    conn = get_db()
    driver = conn.execute("SELECT * FROM drivers WHERE id = ?", (driver_id,)).fetchone()
    if not driver:
        conn.close()
        flash("Driver registration not found.", "danger")
        return redirect(url_for("admin_dashboard"))

    approval_status = "approved" if decision == "approve" else "rejected"
    conn.execute(
        "UPDATE drivers SET approval_status = ? WHERE id = ?",
        (approval_status, driver_id),
    )
    conn.commit()
    conn.close()
    flash(
        f"Driver {driver['full_name']} has been approved."
        if decision == "approve"
        else f"Driver {driver['full_name']} has been rejected.",
        "success" if decision == "approve" else "warning",
    )
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/trips/add", methods=["POST"])
@login_required(role="admin")
def admin_add_trip():
    f = request.form
    if f.get("vehicle_type") != "Van":
        flash("Only Van vehicles can be added.", "danger")
        return redirect(url_for("admin_dashboard"))

    try:
        start_lat = float(f.get("start_lat") or 0.0)
        start_lng = float(f.get("start_lng") or 0.0)
        end_lat = float(f.get("end_lat") or 0.0)
        end_lng = float(f.get("end_lng") or 0.0)
        total_km = float(f["total_km"])
    except (TypeError, ValueError):
        flash("Please enter valid trip coordinates and total KM.", "danger")
        return redirect(url_for("admin_dashboard"))

    conn = get_db()
    conn.execute(
        """INSERT INTO trips (vehicle_type, plate_number, route_from, route_to, departure_time,
                       arrival_time, total_km, start_lat, start_lng, end_lat, end_lng,
                       driver_name, driver_contact_number, duty_status)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (f["vehicle_type"], f["plate_number"], f["route_from"], f["route_to"],
         f["departure_time"], f["arrival_time"], total_km,
         start_lat, start_lng, end_lat, end_lng,
         f.get("driver_name", "Unassigned").strip() or "Unassigned",
         f.get("driver_contact_number", "").strip(), f.get("duty_status", "OFF DUTY")),
    )
    conn.commit()
    conn.close()
    flash("Trip added to schedule.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/trips/<int:trip_id>/depart", methods=["POST"])
@login_required(role="admin")
def admin_depart_trip(trip_id):
    conn = get_db()
    now = datetime.now().strftime("%Y-%m-%d %I:%M:%S %p")
    conn.execute("""UPDATE trips SET status = 'Departed', progress = 0,
                   actual_departure_at = ?, duty_status = 'ON DUTY' WHERE id = ?""", (now, trip_id))
    conn.commit()
    conn.close()
    flash("Trip marked as departed. Live tracking started.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/trips/<int:trip_id>/status", methods=["POST"])
@login_required(role="admin")
def admin_update_status(trip_id):
    new_status = request.form["status"]
    delay_minutes = int(request.form.get("delay_minutes") or 0)
    incident_status = request.form.get("incident_status", "Normal")
    incident_note = request.form.get("incident_note", "").strip()
    duty_status = request.form.get("duty_status", "OFF DUTY")
    terminal_arrival_at = request.form.get("terminal_arrival_at", "").strip() or None
    terminal_interval = request.form.get("terminal_interval_minutes", "").strip()
    terminal_interval = int(terminal_interval) if terminal_interval else None

    conn = get_db()
    trip = conn.execute("SELECT * FROM trips WHERE id = ?", (trip_id,)).fetchone()
    conn.execute(
          """UPDATE trips SET status = ?, delay_minutes = ?, incident_status = ?,
              incident_note = ?, terminal_arrival_at = COALESCE(?, terminal_arrival_at),
              terminal_interval_minutes = COALESCE(?, terminal_interval_minutes),
                     duty_status = ?
              WHERE id = ?""",
          (new_status, delay_minutes if new_status == "Delayed" else 0, incident_status,
                 incident_note or None, terminal_arrival_at, terminal_interval, duty_status, trip_id),
    )

    # Notify every passenger with a confirmed booking on this trip
    bookings = conn.execute(
        "SELECT * FROM bookings WHERE trip_id = ? AND status = 'Confirmed'", (trip_id,)
    ).fetchall()
    trip_label = f"{trip['vehicle_type']} ({trip['plate_number']}) " \
                 f"{trip['route_from']} -> {trip['route_to']}"
    if incident_status == "Breakdown":
        msg = f"ALERT: {trip_label} has a vehicle BREAKDOWN. {incident_note}".strip()
    elif incident_status == "Traffic / Delay":
        msg = f"ALERT: {trip_label} has TRAFFIC / DELAY. {incident_note}".strip()
    elif new_status == "Delayed":
        msg = f"Your {trip_label} is DELAYED by {delay_minutes} minutes."
    elif new_status == "On Time":
        msg = f"Your {trip_label} is now ON TIME."
    else:
        msg = f"Your {trip_label} status is now {new_status.upper()}."
    for b in bookings:
        conn.execute(
            "INSERT INTO notifications (user_id, booking_id, message) VALUES (?,?,?)",
            (b["user_id"], b["id"], msg),
        )
    admin = conn.execute("SELECT id FROM users WHERE role = 'admin' ORDER BY id LIMIT 1").fetchone()
    if admin and (new_status in ("Delayed", "Arrived") or incident_status != "Normal"):
        conn.execute(
            "INSERT INTO notifications (user_id, message) VALUES (?,?)",
            (admin["id"], msg.replace("Your ", "")),
        )

    conn.commit()
    conn.close()
    flash("Trip status updated and passengers notified.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/driver/trips/<int:trip_id>/status", methods=["POST"])
@login_required(role="driver")
def driver_update_status(trip_id):
    report = request.form.get("report", "On Duty").strip()
    delay_minutes = request.form.get("delay_minutes", "").strip()
    note = request.form.get("incident_note", "").strip()

    conn = get_db()
    trip = conn.execute(
        "SELECT * FROM trips WHERE id = ? AND driver_name = ?",
        (trip_id, session["driver_name"]),
    ).fetchone()
    if not trip:
        conn.close()
        flash("This trip is not assigned to you.", "danger")
        return redirect(url_for("driver_dashboard"))

    valid_reports = {"On Duty", "Off Duty", "On Time", "Departed", "Delayed", "Traffic / Delay", "Breakdown", "Arrived"}
    if report not in valid_reports:
        conn.close()
        flash("Please choose a valid trip status.", "danger")
        return redirect(url_for("driver_dashboard"))

    duty_status = "ON DUTY" if report not in ("Off Duty", "Arrived") else "OFF DUTY"
    trip_status = trip["status"]
    incident_status = "Normal"
    parsed_delay = 0

    if report in ("On Duty", "On Time"):
        trip_status = "On Time"
    elif report == "Delayed":
        trip_status = "Delayed"
        try:
            parsed_delay = max(0, int(delay_minutes or 0))
        except ValueError:
            parsed_delay = 0
        incident_status = "Traffic / Delay"
    elif report == "Traffic / Delay":
        trip_status = "Delayed"
        parsed_delay = 0
        incident_status = "Traffic / Delay"
    elif report == "Breakdown":
        trip_status = "Delayed"
        incident_status = "Breakdown"
    elif report == "Departed":
        trip_status = "Departed"
        duty_status = "ON DUTY"
        conn.execute(
            """UPDATE trips SET progress = 0, actual_departure_at = ? WHERE id = ?""",
            (datetime.now().strftime("%Y-%m-%d %I:%M:%S %p"), trip_id),
        )
    elif report == "Arrived":
        trip_status = "Arrived"
        conn.execute(
            "UPDATE trips SET progress = 100, terminal_arrival_at = ? WHERE id = ?",
            (datetime.now().strftime("%Y-%m-%d %I:%M:%S %p"), trip_id),
        )

    conn.execute(
        """UPDATE trips SET status = ?, delay_minutes = ?, duty_status = ?,
           incident_status = ?, incident_note = ? WHERE id = ?""",
        (trip_status, parsed_delay, duty_status, incident_status,
         note or None, trip_id),
    )

    trip_label = f"{trip['vehicle_type']} ({trip['plate_number']}) {trip['route_from']} -> {trip['route_to']}"
    if report == "Departed":
        passenger_message = f"Your {trip_label} has DEPARTED."
        admin_message = f"DRIVER: {session['full_name']} reported DEPARTED — {trip_label}."
    elif report == "Arrived":
        passenger_message = f"Your {trip_label} has ARRIVED at the destination."
        admin_message = f"DRIVER: {session['full_name']} reported ARRIVED — {trip_label}."
    elif report == "Breakdown":
        passenger_message = f"ALERT: {trip_label} reported a BREAKDOWN. {note}".strip()
        admin_message = f"DRIVER: {session['full_name']} reported BREAKDOWN — {trip_label}. {note}".strip()
    elif report == "Traffic / Delay":
        passenger_message = f"ALERT: {trip_label} reported TRAFFIC / DELAY. {note}".strip()
        admin_message = f"DRIVER: {session['full_name']} reported TRAFFIC / DELAY — {trip_label}. {note}".strip()
    elif report == "Delayed":
        passenger_message = f"Your {trip_label} is DELAYED by {parsed_delay} minutes."
        admin_message = f"DRIVER: {session['full_name']} reported DELAY ({parsed_delay} min) — {trip_label}."
    elif report == "Off Duty":
        passenger_message = f"Your {trip_label} driver is OFF DUTY."
        admin_message = f"DRIVER: {session['full_name']} reported OFF DUTY — {trip_label}."
    elif report == "On Duty":
        passenger_message = f"Your {trip_label} driver is ON DUTY."
        admin_message = f"DRIVER: {session['full_name']} reported ON DUTY — {trip_label}."
    else:
        passenger_message = f"Your {trip_label} is ON TIME."
        admin_message = f"DRIVER: {session['full_name']} reported ON TIME — {trip_label}."

    bookings = conn.execute(
        "SELECT * FROM bookings WHERE trip_id = ? AND status = 'Confirmed'",
        (trip_id,),
    ).fetchall()
    for booking in bookings:
        conn.execute(
            "INSERT INTO notifications (user_id, booking_id, message) VALUES (?,?,?)",
            (booking["user_id"], booking["id"], passenger_message),
        )

    admins = conn.execute("SELECT id FROM users WHERE role = 'admin'").fetchall()
    for admin in admins:
        conn.execute(
            "INSERT INTO notifications (user_id, message) VALUES (?,?)",
            (admin["id"], admin_message),
        )

    conn.commit()
    conn.close()
    flash("Status submitted. The admin and passengers have been notified.", "success")
    return redirect(url_for("driver_dashboard"))


@app.route("/admin/notifications")
@login_required(role="admin")
def admin_notifications():
    conn = get_db()
    notifs = conn.execute(
        "SELECT * FROM notifications WHERE user_id = ? ORDER BY created_at DESC",
        (session["user_id"],),
    ).fetchall()
    conn.execute("UPDATE notifications SET is_read = 1 WHERE user_id = ?", (session["user_id"],))
    conn.commit()
    conn.close()
    return render_template("admin_notifications.html", notifications=notifs)


@app.route("/driver/bookings/<int:booking_id>/<decision>", methods=["POST"])
@login_required(role="driver")
def driver_booking_decision(booking_id, decision):
    if decision not in ("confirm", "reject"):
        flash("Invalid booking decision.", "danger")
        return redirect(url_for("driver_dashboard"))

    conn = get_db()
    booking = conn.execute(
        """SELECT b.*, t.driver_name, t.vehicle_type, t.plate_number,
                  t.route_from, t.route_to
           FROM bookings b JOIN trips t ON b.trip_id = t.id
           WHERE b.id = ? AND t.driver_name = ?""",
        (booking_id, session["driver_name"]),
    ).fetchone()
    if not booking:
        conn.close()
        flash("Booking not found or not assigned to you.", "danger")
        return redirect(url_for("driver_dashboard"))
    if booking["status"] != "Pending":
        conn.close()
        flash("This booking has already been reviewed.", "warning")
        return redirect(url_for("driver_dashboard"))

    new_status = "Confirmed" if decision == "confirm" else "Rejected"
    conn.execute("UPDATE bookings SET status = ? WHERE id = ?", (new_status, booking_id))

    if new_status == "Confirmed":
        message = (f"Your booking #{booking_id} is CONFIRMED by driver {session['full_name']}: "
                   f"{booking['route_from']} -> {booking['route_to']}, seat #{booking['seat_no']}.")
    else:
        message = (f"Your booking #{booking_id} was REJECTED by driver {session['full_name']}: "
                   f"{booking['route_from']} -> {booking['route_to']}, seat #{booking['seat_no']}.")
    conn.execute(
        "INSERT INTO notifications (user_id, booking_id, message) VALUES (?,?,?)",
        (booking["user_id"], booking_id, message),
    )

    conn.commit()
    conn.close()
    flash("Booking confirmed." if new_status == "Confirmed" else "Booking rejected.", "success")
    return redirect(url_for("driver_dashboard"))


@app.route("/admin/bookings")
@login_required(role="admin")
def admin_bookings():
    search = request.args.get("q", "").strip()
    booking_status = request.args.get("status", "All")
    valid_statuses = ("Pending", "Confirmed", "Rejected", "Cancelled", "Completed")
    conn = get_db()
    query = """SELECT b.*, u.full_name, t.vehicle_type, t.plate_number, t.route_from, t.route_to
               FROM bookings b
               JOIN users u ON b.user_id = u.id
               JOIN trips t ON b.trip_id = t.id
               WHERE 1 = 1"""
    params = []
    if search:
        query += " AND (u.full_name LIKE ? OR t.plate_number LIKE ? OR t.route_from LIKE ? OR t.route_to LIKE ?)"
        search_pattern = f"%{search}%"
        params.extend([search_pattern] * 4)
    if booking_status in valid_statuses:
        query += " AND b.status = ?"
        params.append(booking_status)
    else:
        booking_status = "All"
    query += " ORDER BY b.booked_at DESC"
    rows = conn.execute(query, params).fetchall()
    conn.close()
    return render_template(
        "admin_bookings.html", bookings=rows, search=search,
        booking_status=booking_status, booking_statuses=valid_statuses,
    )


# ---------------------------------------------------------------------------
if __name__ == "__main__":
    init_db()
    start_tracking_simulation()
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", "5000")),
        debug=app.config["DEBUG"],
        use_reloader=False,
    )
