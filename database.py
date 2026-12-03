"""
Database helper module for CarTrack.
Handles connection, initialization, and seed data.
"""
import sqlite3
import os
import shutil
from werkzeug.security import generate_password_hash

APP_DIR = os.path.dirname(os.path.abspath(__file__))
# Railway exposes RAILWAY_VOLUME_MOUNT_PATH automatically when a Volume is
# attached. CARTRACK_DATA_DIR remains available for local/custom deployments.
DATA_DIR = os.path.abspath(
    os.environ.get("CARTRACK_DATA_DIR")
    or os.environ.get("RAILWAY_VOLUME_MOUNT_PATH")
    or APP_DIR
)
BUNDLED_DB_PATH = os.path.join(APP_DIR, "tracking.db")
DB_PATH = os.path.join(DATA_DIR, "tracking.db")


def get_db():
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


def apply_deployment_password_overrides(conn):
    """Replace bundled demo passwords when deployment secrets are supplied."""
    overrides = (
        ("CARTRACK_ADMIN_PASSWORD", "users", "admin", "admin"),
        ("CARTRACK_DEMO_PASSENGER_PASSWORD", "users", "juan", "user"),
        ("CARTRACK_DEMO_DRIVER_PASSWORD", "drivers", "pedro", None),
    )
    for env_name, table, username, role in overrides:
        password = os.environ.get(env_name, "")
        if not password:
            continue
        if not 8 <= len(password) <= 128:
            raise RuntimeError(f"{env_name} must contain between 8 and 128 characters")
        if role:
            row = conn.execute(
                f"SELECT id FROM {table} WHERE username = ? AND role = ? LIMIT 1",
                (username, role),
            ).fetchone()
        else:
            row = conn.execute(
                f"SELECT id FROM {table} WHERE username = ? LIMIT 1",
                (username,),
            ).fetchone()
        if row:
            password_hash = generate_password_hash(password)
            if role:
                conn.execute(
                    f"UPDATE {table} SET password = ? WHERE username = ? AND role = ?",
                    (password_hash, username, role),
                )
            else:
                conn.execute(
                    f"UPDATE {table} SET password = ? WHERE username = ?",
                    (password_hash, username),
                )


def init_db():
    """Prepare persistent storage, migrate tables, and seed data if needed."""
    os.makedirs(DATA_DIR, exist_ok=True)

    # On the first boot with an empty Railway Volume, copy the project's
    # bundled database once so its sample records are retained. On later boots
    # the persistent copy is left untouched.
    if not os.path.exists(DB_PATH) and os.path.isfile(BUNDLED_DB_PATH):
        if os.path.abspath(BUNDLED_DB_PATH) != os.path.abspath(DB_PATH):
            shutil.copy2(BUNDLED_DB_PATH, DB_PATH)

    first_time = not os.path.exists(DB_PATH)
    conn = get_db()
    conn.execute("PRAGMA journal_mode = WAL")
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "schema.sql")) as f:
        conn.executescript(f.read())
    migrate_trips(conn)
    migrate_booking_statuses(conn)
    migrate_booking_payments(conn)
    migrate_driver_contacts(conn)
    migrate_passenger_contacts(conn)
    conn.execute(
        """CREATE TABLE IF NOT EXISTS driver_ratings (
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               booking_id INTEGER NOT NULL UNIQUE,
               user_id INTEGER NOT NULL,
               driver_name TEXT NOT NULL,
               rating INTEGER NOT NULL CHECK(rating BETWEEN 1 AND 5),
               feedback TEXT,
               created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
               FOREIGN KEY(booking_id) REFERENCES bookings(id),
               FOREIGN KEY(user_id) REFERENCES users(id)
           )"""
    )
    remove_bus_trips(conn)
    remove_cagayan_de_oro_trip(conn)
    remove_butuan_cantilan_routes(conn)
    remove_tagum_davao_routes(conn)
    remove_test_trip_abc_999(conn)
    ensure_madrid_surigao_trip(conn)
    ensure_route_coordinates(conn)
    ensure_demo_driver(conn)
    ensure_tnd_2472_driver(conn)
    ensure_but_2474_driver(conn)
    ensure_mad_2475_driver(conn)
    ensure_sur_2468_driver(conn)
    ensure_sur_2471_driver(conn)
    ensure_extra_named_trips(conn)
    apply_deployment_password_overrides(conn)
    conn.commit()

    if first_time:
        seed_data(conn)

    conn.close()


def migrate_trips(conn):
    """Add operational tracking fields to databases created by older versions."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(trips)").fetchall()}
    migrations = {
        "driver_name": "ALTER TABLE trips ADD COLUMN driver_name TEXT DEFAULT 'Unassigned'",
        "duty_status": "ALTER TABLE trips ADD COLUMN duty_status TEXT NOT NULL DEFAULT 'OFF DUTY'",
        "terminal_arrival_at": "ALTER TABLE trips ADD COLUMN terminal_arrival_at TEXT",
        "terminal_interval_minutes": "ALTER TABLE trips ADD COLUMN terminal_interval_minutes INTEGER",
        "actual_departure_at": "ALTER TABLE trips ADD COLUMN actual_departure_at TEXT",
        "incident_status": "ALTER TABLE trips ADD COLUMN incident_status TEXT NOT NULL DEFAULT 'Normal'",
        "incident_note": "ALTER TABLE trips ADD COLUMN incident_note TEXT",
    }
    for name, statement in migrations.items():
        if name not in columns:
            conn.execute(statement)


def migrate_passenger_contacts(conn):
    """Add passenger contact numbers to existing accounts."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(users)").fetchall()}
    if "contact_number" not in columns:
        conn.execute("ALTER TABLE users ADD COLUMN contact_number TEXT NOT NULL DEFAULT ''")
    if "email" not in columns:
        conn.execute("ALTER TABLE users ADD COLUMN email TEXT NOT NULL DEFAULT ''")
    conn.execute(
        "UPDATE users SET contact_number = '09123456789' WHERE LOWER(TRIM(username)) = 'juan' AND (contact_number IS NULL OR contact_number = '')"
    )


def migrate_booking_statuses(conn):
    """Rebuild the bookings table when needed to support Pending and Rejected statuses."""
    sql = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='bookings'"
    ).fetchone()[0] or ""
    if "Pending" in sql:
        return

    columns = conn.execute("PRAGMA table_info(bookings)").fetchall()
    column_names = {row[1] for row in columns}

    conn.execute("PRAGMA foreign_keys = OFF")
    notifications = conn.execute("SELECT * FROM notifications").fetchall()
    bookings = conn.execute("SELECT * FROM bookings").fetchall()

    conn.execute("DROP TABLE notifications")
    conn.execute("DROP TABLE bookings")
    conn.execute(
        """CREATE TABLE bookings (
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               user_id INTEGER NOT NULL,
               trip_id INTEGER NOT NULL,
               km_from REAL NOT NULL,
               km_to REAL NOT NULL,
               fare REAL NOT NULL,
               seat_no INTEGER,
               payment_method TEXT NOT NULL DEFAULT 'Cash',
               payment_status TEXT NOT NULL DEFAULT 'Pay at Boarding',
               payment_reference TEXT,
               status TEXT NOT NULL DEFAULT 'Pending'
                   CHECK(status IN ('Pending','Confirmed','Rejected','Cancelled','Completed')),
               approval_status TEXT NOT NULL DEFAULT 'Pending',
               booked_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
               FOREIGN KEY(user_id) REFERENCES users(id),
               FOREIGN KEY(trip_id) REFERENCES trips(id)
           )"""
    )
    conn.execute(
        """CREATE TABLE notifications (
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               user_id INTEGER NOT NULL,
               booking_id INTEGER,
               message TEXT NOT NULL,
               is_read INTEGER DEFAULT 0,
               created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
               FOREIGN KEY(user_id) REFERENCES users(id),
               FOREIGN KEY(booking_id) REFERENCES bookings(id)
           )"""
    )

    for row in bookings:
        values = dict(row)
        old_status = values.get("status", "Pending")
        status = "Pending" if old_status == "Confirmed" else old_status
        approval_status = "Confirmed" if old_status == "Confirmed" else "Pending"
        conn.execute(
            """INSERT INTO bookings
               (id,user_id,trip_id,km_from,km_to,fare,seat_no,payment_method,
                payment_status,payment_reference,status,approval_status,booked_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (values["id"], values["user_id"], values["trip_id"], values["km_from"],
             values["km_to"], values["fare"], values.get("seat_no"),
             values.get("payment_method", "Cash"), values.get("payment_status", "Pay at Boarding"),
             values.get("payment_reference"), status, approval_status,
             values.get("booked_at")),
        )

    for notice in notifications:
        values = dict(notice)
        conn.execute(
            "INSERT INTO notifications (id,user_id,booking_id,message,is_read,created_at) VALUES (?,?,?,?,?,?)",
            (values["id"], values["user_id"], values.get("booking_id"), values["message"],
             values.get("is_read", 0), values.get("created_at")),
        )

    conn.execute("PRAGMA foreign_keys = ON")


def migrate_booking_payments(conn):
    """Add payment fields to databases created before payment options existed."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(bookings)").fetchall()}
    migrations = {
        "boarding_point": "ALTER TABLE bookings ADD COLUMN boarding_point TEXT NOT NULL DEFAULT ''",
        "dropoff_point": "ALTER TABLE bookings ADD COLUMN dropoff_point TEXT NOT NULL DEFAULT ''",
        "boarding_lat": "ALTER TABLE bookings ADD COLUMN boarding_lat REAL",
        "boarding_lng": "ALTER TABLE bookings ADD COLUMN boarding_lng REAL",
        "dropoff_lat": "ALTER TABLE bookings ADD COLUMN dropoff_lat REAL",
        "dropoff_lng": "ALTER TABLE bookings ADD COLUMN dropoff_lng REAL",
        "ride_date": "ALTER TABLE bookings ADD COLUMN ride_date TEXT",
        "payment_method": "ALTER TABLE bookings ADD COLUMN payment_method TEXT NOT NULL DEFAULT 'Cash'",
        "payment_status": "ALTER TABLE bookings ADD COLUMN payment_status TEXT NOT NULL DEFAULT 'Pay at Boarding'",
        "payment_reference": "ALTER TABLE bookings ADD COLUMN payment_reference TEXT",
    }
    for name, statement in migrations.items():
        if name not in columns:
            conn.execute(statement)


def migrate_driver_contacts(conn):
    """Add contact numbers to existing driver and trip records."""
    driver_columns = {row[1] for row in conn.execute("PRAGMA table_info(drivers)").fetchall()}
    if "contact_number" not in driver_columns:
        conn.execute("ALTER TABLE drivers ADD COLUMN contact_number TEXT NOT NULL DEFAULT ''")
    if "email" not in driver_columns:
        conn.execute("ALTER TABLE drivers ADD COLUMN email TEXT NOT NULL DEFAULT ''")
    if "driver_id_number" not in driver_columns:
        conn.execute("ALTER TABLE drivers ADD COLUMN driver_id_number TEXT NOT NULL DEFAULT ''")
    if "licence_file" not in driver_columns:
        conn.execute("ALTER TABLE drivers ADD COLUMN licence_file TEXT NOT NULL DEFAULT ''")
    if "biodata_file" not in driver_columns:
        conn.execute("ALTER TABLE drivers ADD COLUMN biodata_file TEXT NOT NULL DEFAULT ''")
    if "approval_status" not in driver_columns:
        conn.execute("ALTER TABLE drivers ADD COLUMN approval_status TEXT NOT NULL DEFAULT 'approved'")
    conn.execute("UPDATE drivers SET approval_status = 'approved' WHERE approval_status IS NULL OR approval_status = ''")

    trip_columns = {row[1] for row in conn.execute("PRAGMA table_info(trips)").fetchall()}
    if "driver_contact_number" not in trip_columns:
        conn.execute("ALTER TABLE trips ADD COLUMN driver_contact_number TEXT DEFAULT ''")

    driver_contacts = {
        "Pedro Santos": "0917-000-0001",
        "Ferdinand Marcos": "0917-000-0002",
        "Ronald Dela Rosa": "0917-000-0003",
        "Robin Padilla": "0917-000-0004",
        "Cardo Dalisay": "0917-000-0005",
        "Manny Pacquiao": "0917-000-0006",
    }
    for name, number in driver_contacts.items():
        conn.execute(
            "INSERT OR IGNORE INTO drivers (username, password, full_name, contact_number) "
            "VALUES (?, ?, ?, ?)",
            (name.lower().replace(" ", "_"), generate_password_hash("driver123"), name, number),
        )
        conn.execute("UPDATE drivers SET contact_number = ? WHERE full_name = ?", (number, name))
        conn.execute(
            "UPDATE trips SET driver_contact_number = ? WHERE driver_name = ?",
            (number, name),
        )

    conn.execute(
        """UPDATE trips
           SET driver_contact_number = COALESCE(
               (SELECT d.contact_number FROM drivers d WHERE d.full_name = trips.driver_name),
               driver_contact_number,
               ''
           )"""
    )


def ensure_demo_driver(conn):
    """Add the sample driver account to existing databases as well as new ones."""
    conn.execute(
        """INSERT OR IGNORE INTO drivers (username, password, full_name, contact_number)
           VALUES (?,?,?,?)""",
        ("pedro", generate_password_hash("driver123"), "Pedro Santos", "0917-000-0001"),
    )
    conn.execute(
        """UPDATE trips SET driver_name = 'Pedro Santos'
           WHERE driver_name = 'Unassigned'
             AND id = (SELECT id FROM trips WHERE driver_name = 'Unassigned' ORDER BY id LIMIT 1)"""
    )


def ensure_tnd_2472_driver(conn):
    """Keep Van TND-2472 assigned to its current driver."""
    conn.execute(
        "UPDATE trips SET driver_name = 'Ferdinand Marcos' WHERE plate_number = 'TND-2472'"
    )


def ensure_but_2474_driver(conn):
    """Keep Van BUT-2474 assigned to its current driver."""
    conn.execute(
        "UPDATE trips SET driver_name = 'Ronald Dela Rosa' WHERE plate_number = 'BUT-2474'"
    )


def ensure_mad_2475_driver(conn):
    """Keep Van MAD-2475 assigned to its current driver."""
    conn.execute(
        "UPDATE trips SET driver_name = 'Robin Padilla' WHERE plate_number = 'MAD-2475'"
    )


def ensure_sur_2468_driver(conn):
    """Keep Van SUR-2468 assigned to its current driver."""
    conn.execute(
        "UPDATE trips SET driver_name = 'Cardo Dalisay' WHERE plate_number = 'SUR-2468'"
    )


def ensure_sur_2471_driver(conn):
    """Keep Van SUR-2471 assigned to its current driver."""
    conn.execute(
        "UPDATE trips SET driver_name = 'Manny Pacquiao' WHERE plate_number = 'SUR-2471'"
    )


def ensure_extra_named_trips(conn):
    """Ensure 14 additional scheduled trips and approved accounts for their drivers."""
    extra_trips = [
        ("CT-2501", "Surigao City", "Butuan City", "06:30 AM", "09:30 AM", 120.0, 9.7900, 125.4910, 8.9475, 125.5406, "Miguel Santos"),
        ("CT-2502", "Surigao City", "Tandag", "07:15 AM", "10:15 AM", 150.0, 9.7900, 125.4910, 9.0783, 126.1986, "Andrea Reyes"),
        ("CT-2503", "Tandag", "Butuan City", "08:00 AM", "11:00 AM", 110.0, 9.0783, 126.1986, 8.9475, 125.5406, "Joshua Dela Cruz"),
        ("CT-2504", "Butuan City", "Surigao City", "08:45 AM", "11:45 AM", 120.0, 8.9475, 125.5406, 9.7900, 125.4910, "Camille Mendoza"),
        ("CT-2505", "Madrid", "Surigao City", "09:30 AM", "01:30 PM", 180.0, 9.2630, 125.9630, 9.7900, 125.4910, "Gabriel Bautista"),
        ("CT-2506", "Cantilan", "Tandag", "10:15 AM", "11:45 AM", 60.0, 9.2359, 126.0481, 9.0783, 126.1986, "Sofia Villanueva"),
        ("CT-2507", "Surigao City", "Butuan City", "11:30 AM", "02:30 PM", 120.0, 9.7900, 125.4910, 8.9475, 125.5406, "Daniel Navarro"),
        ("CT-2508", "Surigao City", "Tandag", "12:45 PM", "03:45 PM", 150.0, 9.7900, 125.4910, 9.0783, 126.1986, "Angela Flores"),
        ("CT-2509", "Tandag", "Butuan City", "01:30 PM", "04:30 PM", 110.0, 9.0783, 126.1986, 8.9475, 125.5406, "Nathaniel Garcia"),
        ("CT-2510", "Butuan City", "Surigao City", "02:15 PM", "05:15 PM", 120.0, 8.9475, 125.5406, 9.7900, 125.4910, "Patricia Ramos"),
        ("CT-2511", "Madrid", "Surigao City", "03:30 PM", "07:30 PM", 180.0, 9.2630, 125.9630, 9.7900, 125.4910, "Elijah Fernandez"),
        ("CT-2512", "Cantilan", "Tandag", "04:15 PM", "05:45 PM", 60.0, 9.2359, 126.0481, 9.0783, 126.1986, "Jasmine Castillo"),
        ("CT-2513", "Surigao City", "Butuan City", "06:30 PM", "09:30 PM", 120.0, 9.7900, 125.4910, 8.9475, 125.5406, "Adrian Morales"),
        ("CT-2514", "Surigao City", "Tandag", "08:15 PM", "11:15 PM", 150.0, 9.7900, 125.4910, 9.0783, 126.1986, "Nicole Salazar"),
    ]

    for plate, route_from, route_to, departure, arrival, total_km, start_lat, start_lng, end_lat, end_lng, driver_name in extra_trips:
        username = "_".join(driver_name.lower().replace(".", "").split())
        conn.execute(
            """INSERT OR IGNORE INTO drivers
               (username, password, full_name, contact_number, approval_status)
               VALUES (?, ?, ?, '', 'approved')""",
            (username, generate_password_hash("driver123"), driver_name),
        )
        existing = conn.execute("SELECT 1 FROM trips WHERE plate_number = ?", (plate,)).fetchone()
        if existing:
            conn.execute("UPDATE trips SET driver_name = ? WHERE plate_number = ?", (driver_name, plate))
            continue
        conn.execute(
            """INSERT INTO trips
               (vehicle_type, plate_number, route_from, route_to, departure_time,
                arrival_time, total_km, status, start_lat, start_lng, end_lat,
                end_lng, progress, driver_name, duty_status)
               VALUES ('Van',?,?,?,?,?,?,?,?,?,?,?,?,?, 'OFF DUTY')""",
            (plate, route_from, route_to, departure, arrival, total_km, "On Time",
             start_lat, start_lng, end_lat, end_lng, 0, driver_name),
        )


def remove_bus_trips(conn):
    """Remove Bus trips and their dependent booking data from existing databases."""
    conn.execute(
        """DELETE FROM notifications
           WHERE booking_id IN (
               SELECT id FROM bookings
               WHERE trip_id IN (SELECT id FROM trips WHERE vehicle_type = 'Bus')
           )"""
    )
    conn.execute(
        """DELETE FROM bookings
           WHERE trip_id IN (SELECT id FROM trips WHERE vehicle_type = 'Bus')"""
    )
    conn.execute("DELETE FROM trips WHERE vehicle_type = 'Bus'")


def remove_cagayan_de_oro_trip(conn):
    """Remove the retired Cagayan de Oro to Butuan route and its bookings."""
    route_filter = "LOWER(TRIM(route_from)) = 'cagayan de oro' AND LOWER(TRIM(route_to)) = 'butuan city'"
    conn.execute(
        f"""DELETE FROM notifications
            WHERE booking_id IN (
                SELECT id FROM bookings
                WHERE trip_id IN (SELECT id FROM trips WHERE {route_filter})
            )"""
    )
    conn.execute(
        f"""DELETE FROM bookings
            WHERE trip_id IN (SELECT id FROM trips WHERE {route_filter})"""
    )
    conn.execute(f"DELETE FROM trips WHERE {route_filter}")


def remove_butuan_cantilan_routes(conn):
    """Remove retired Butuan to Cantilan routes and their dependent booking data."""
    route_filter = (
        "((LOWER(TRIM(route_from)) = 'cantilan' AND LOWER(TRIM(route_to)) = 'butuan city') OR "
        "(LOWER(TRIM(route_from)) = 'butuan city' AND LOWER(TRIM(route_to)) = 'cantilan') OR "
        "(LOWER(TRIM(route_from)) = 'cantilan' AND LOWER(TRIM(route_to)) = 'butuan') OR "
        "(LOWER(TRIM(route_from)) = 'butuan' AND LOWER(TRIM(route_to)) = 'cantilan'))"
    )
    conn.execute(
        f"""DELETE FROM notifications
            WHERE booking_id IN (
                SELECT id FROM bookings
                WHERE trip_id IN (SELECT id FROM trips WHERE {route_filter})
            )"""
    )
    conn.execute(
        f"""DELETE FROM bookings
            WHERE trip_id IN (SELECT id FROM trips WHERE {route_filter})"""
    )
    conn.execute(f"DELETE FROM trips WHERE {route_filter}")


def remove_tagum_davao_routes(conn):
    """Remove retired Tagum to Davao routes and dependent booking data."""
    route_filter = (
        "((LOWER(TRIM(route_from)) = 'tagum' AND LOWER(TRIM(route_to)) = 'davao city') OR "
        "(LOWER(TRIM(route_from)) = 'davao city' AND LOWER(TRIM(route_to)) = 'tagum'))"
    )
    conn.execute(
        f"""DELETE FROM notifications
            WHERE booking_id IN (
                SELECT id FROM bookings
                WHERE trip_id IN (SELECT id FROM trips WHERE {route_filter})
            )"""
    )
    conn.execute(
        f"""DELETE FROM bookings
            WHERE trip_id IN (SELECT id FROM trips WHERE {route_filter})"""
    )
    conn.execute(f"DELETE FROM trips WHERE {route_filter}")


def remove_test_trip_abc_999(conn):
    """Remove the temporary validation trip used during testing."""
    conn.execute(
        """DELETE FROM notifications
            WHERE booking_id IN (
                SELECT id FROM bookings
                WHERE trip_id IN (SELECT id FROM trips WHERE LOWER(TRIM(plate_number)) = 'abc-999')
            )"""
    )
    conn.execute(
        "DELETE FROM bookings WHERE trip_id IN (SELECT id FROM trips WHERE LOWER(TRIM(plate_number)) = 'abc-999')"
    )
    conn.execute("DELETE FROM trips WHERE LOWER(TRIM(plate_number)) = 'abc-999'")


def ensure_route_coordinates(conn):
    """Keep endpoint coordinates aligned with the actual route terminals."""
    coordinates = {
        "surigao city": (9.7900, 125.4910),
        "butuan city": (8.9475, 125.5406),
        "tandag": (9.0783, 126.1986),
        "cantilan": (9.2359, 126.0481),
        "madrid": (9.2630, 125.9630),
    }
    for route_name, (lat, lng) in coordinates.items():
        conn.execute(
            "UPDATE trips SET start_lat = ?, start_lng = ? WHERE LOWER(TRIM(route_from)) = ?",
            (lat, lng, route_name),
        )
        conn.execute(
            "UPDATE trips SET end_lat = ?, end_lng = ? WHERE LOWER(TRIM(route_to)) = ?",
            (lat, lng, route_name),
        )


def ensure_madrid_surigao_trip(conn):
    """Add the Madrid to Surigao City Van trip if it is not already present."""
    existing = conn.execute(
        """SELECT 1 FROM trips
           WHERE LOWER(TRIM(route_from)) = 'madrid'
             AND LOWER(TRIM(route_to)) = 'surigao city'"""
    ).fetchone()
    if existing:
        return

    conn.execute(
        """INSERT INTO trips
           (vehicle_type, plate_number, route_from, route_to, departure_time,
            arrival_time, total_km, start_lat, start_lng, end_lat, end_lng)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        ("Van", "MAD-2475", "Madrid", "Surigao City", "08:00 AM", "12:00 PM", 180,
         9.2630, 125.9630, 9.7890, 125.4950),
    )


def seed_data(conn):
    cur = conn.cursor()

    # --- Default accounts ---
    cur.execute(
        "INSERT INTO users (username, password, full_name, role) VALUES (?,?,?,?)",
        ("admin", generate_password_hash("admin123"), "System Admin", "admin"),
    )
    cur.execute(
        "INSERT INTO users (username, password, full_name, contact_number, role) VALUES (?,?,?,?,?)",
        ("juan", generate_password_hash("user123"), "Juan Dela Cruz", "09123456789", "user"),
    )

    # --- Sample routes (Caraga region reference coordinates) ---
    trips = []
    for t in trips:
        cur.execute(
            """INSERT INTO trips
               (vehicle_type, plate_number, route_from, route_to, departure_time,
                arrival_time, total_km, start_lat, start_lng, end_lat, end_lng)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            t,
        )

    conn.commit()
