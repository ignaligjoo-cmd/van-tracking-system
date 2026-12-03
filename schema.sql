-- CarTrack - Database Schema

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    password TEXT NOT NULL,
    full_name TEXT NOT NULL,
    contact_number TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL CHECK(role IN ('user','admin')),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS drivers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    password TEXT NOT NULL,
    full_name TEXT NOT NULL,
    contact_number TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    driver_id_number TEXT NOT NULL DEFAULT '',
    licence_file TEXT NOT NULL DEFAULT '',
    biodata_file TEXT NOT NULL DEFAULT '',
    approval_status TEXT NOT NULL DEFAULT 'approved'
        CHECK(approval_status IN ('pending','approved','rejected')),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS trips (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vehicle_type TEXT NOT NULL CHECK(vehicle_type = 'Van'),
    plate_number TEXT NOT NULL,
    route_from TEXT NOT NULL,
    route_to TEXT NOT NULL,
    departure_time TEXT NOT NULL,
    arrival_time TEXT NOT NULL,
    total_km REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'On Time' CHECK(status IN ('On Time','Delayed','Departed','Arrived','Cancelled')),
    delay_minutes INTEGER DEFAULT 0,
    start_lat REAL NOT NULL,
    start_lng REAL NOT NULL,
    end_lat REAL NOT NULL,
    end_lng REAL NOT NULL,
    progress REAL DEFAULT 0,
    driver_name TEXT DEFAULT 'Unassigned',
    driver_contact_number TEXT DEFAULT '',
    duty_status TEXT NOT NULL DEFAULT 'OFF DUTY' CHECK(duty_status IN ('ON DUTY','OFF DUTY')),
    terminal_arrival_at TEXT,
    terminal_interval_minutes INTEGER,
    actual_departure_at TEXT,
    incident_status TEXT NOT NULL DEFAULT 'Normal' CHECK(incident_status IN ('Normal','Traffic / Delay','Breakdown')),
    incident_note TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TRIGGER IF NOT EXISTS trips_van_only_insert
BEFORE INSERT ON trips
WHEN NEW.vehicle_type != 'Van'
BEGIN
    SELECT RAISE(ABORT, 'Only Van trips are supported');
END;

CREATE TRIGGER IF NOT EXISTS trips_van_only_update
BEFORE UPDATE OF vehicle_type ON trips
WHEN NEW.vehicle_type != 'Van'
BEGIN
    SELECT RAISE(ABORT, 'Only Van trips are supported');
END;

CREATE TABLE IF NOT EXISTS bookings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    trip_id INTEGER NOT NULL,
    km_from REAL NOT NULL,
    km_to REAL NOT NULL,
    boarding_point TEXT NOT NULL DEFAULT '',
    dropoff_point TEXT NOT NULL DEFAULT '',
    boarding_lat REAL,
    boarding_lng REAL,
    dropoff_lat REAL,
    dropoff_lng REAL,
    ride_date TEXT,
    fare REAL NOT NULL,
    seat_no INTEGER,
    payment_method TEXT NOT NULL DEFAULT 'Cash',
    payment_status TEXT NOT NULL DEFAULT 'Pay at Boarding',
    payment_reference TEXT,
    status TEXT NOT NULL DEFAULT 'Pending' CHECK(status IN ('Pending','Confirmed','Rejected','Cancelled','Completed')),
    approval_status TEXT NOT NULL DEFAULT 'Pending',
    booked_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(user_id) REFERENCES users(id),
    FOREIGN KEY(trip_id) REFERENCES trips(id)
);

CREATE TABLE IF NOT EXISTS driver_ratings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    booking_id INTEGER NOT NULL UNIQUE,
    user_id INTEGER NOT NULL,
    driver_name TEXT NOT NULL,
    rating INTEGER NOT NULL CHECK(rating BETWEEN 1 AND 5),
    feedback TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(booking_id) REFERENCES bookings(id),
    FOREIGN KEY(user_id) REFERENCES users(id)
);

CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    booking_id INTEGER,
    message TEXT NOT NULL,
    is_read INTEGER DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(user_id) REFERENCES users(id),
    FOREIGN KEY(booking_id) REFERENCES bookings(id)
);
