import re
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import app as cartrack


class EmptyResult:
    def fetchone(self):
        return None


class EmptyConnection:
    def execute(self, *_args, **_kwargs):
        return EmptyResult()

    def close(self):
        pass


class SecurityTests(unittest.TestCase):
    def setUp(self):
        cartrack.app.config.update(TESTING=True, SECRET_KEY="test-secret")
        self.client = cartrack.app.test_client()

    def test_health_endpoint_returns_ok(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"status": "ok"})

    def test_post_without_csrf_token_is_rejected(self):
        response = self.client.post("/login", data={"username": "demo", "password": "demo"})
        self.assertEqual(response.status_code, 400)

    def test_valid_csrf_token_allows_login_handler(self):
        self.client.get("/login")
        with self.client.session_transaction() as session:
            token = session["_csrf_token"]

        with patch.object(cartrack, "get_db", return_value=EmptyConnection()):
            response = self.client.post(
                "/login",
                data={"username": "demo", "password": "demo", "csrf_token": token},
            )
        self.assertEqual(response.status_code, 200)

    def test_every_post_form_includes_csrf_token(self):
        template_dir = Path(cartrack.app.root_path) / "templates"
        for template_path in template_dir.glob("*.html"):
            source = template_path.read_text(encoding="utf-8")
            for match in re.finditer(r"<form\b[^>]*>", source, flags=re.IGNORECASE):
                opening_tag = match.group(0)
                if not re.search(r"\bmethod\s*=\s*[\"']POST[\"']", opening_tag, re.IGNORECASE):
                    continue
                closing = source.find("</form>", match.end())
                self.assertNotEqual(closing, -1, f"Unclosed form in {template_path.name}")
                form_markup = source[match.end():closing]
                self.assertIn('name="csrf_token"', form_markup, template_path.name)

    def test_authenticated_navigation_uses_csrf_protected_logout(self):
        with cartrack.app.test_request_context("/"):
            cartrack.session.update(user_id=1, full_name="Demo User", role="user")
            html = cartrack.render_template("base.html")
        self.assertIn('action="/logout"', html)
        self.assertIn('method="POST"', html)
        self.assertIn('name="csrf_token"', html)
        self.assertIn('class="dashboard-nav-link logout"', html)

    def test_password_policy_enforces_length_on_server(self):
        self.assertFalse(cartrack.password_is_valid("short7"))
        self.assertTrue(cartrack.password_is_valid("long-enough-password"))
        self.assertFalse(cartrack.password_is_valid("x" * 129))

    def test_both_registration_forms_reject_short_passwords(self):
        registration_forms = (
            ("/register", b"Passenger account"),
            ("/register-driver", b"Driver account"),
        )
        for endpoint, expected_template_text in registration_forms:
            self.client.get(endpoint)
            with self.client.session_transaction() as session:
                token = session["_csrf_token"]
            response = self.client.post(
                endpoint,
                data={
                    "csrf_token": token,
                    "username": "new-demo",
                    "full_name": "Demo User",
                    "contact_number": "09170000000",
                    "email": "demo@example.com",
                    "password": "short7",
                },
            )
            self.assertEqual(response.status_code, 200)
            self.assertIn(b"Password must be between 8 and 128 characters", response.data)
            self.assertIn(expected_template_text, response.data)


class TripRuleTests(unittest.TestCase):
    def test_booking_payment_options_match_server_acceptance(self):
        trip = {
            "id": 1,
            "route_from": "Surigao City",
            "route_to": "Butuan City",
            "vehicle_type": "Van",
            "total_km": 100,
            "driver_name": "Demo Driver",
            "driver_contact_number": "",
            "start_lat": 9.78,
            "start_lng": 125.49,
        }
        with cartrack.app.test_request_context("/book/1"):
            html = cartrack.render_template(
                "book_trip.html",
                trip=trip,
                passenger_seats=cartrack.PASSENGER_SEATS,
                seat_positions=cartrack.SEAT_POSITIONS,
                occupied_seats=set(),
                base_fare=cartrack.BASE_FARE,
                rate_per_km=cartrack.RATE_PER_KM,
            )
        for method in cartrack.PAYMENT_METHODS:
            self.assertIn(f'name="payment_method" value="{method}"', html)

    def test_eta_uses_progress_instead_of_plate_specific_override(self):
        trip = {
            "plate_number": "TND-2472",
            "departure_time": "08:00 AM",
            "arrival_time": "10:00 AM",
            "progress": 50,
            "delay_minutes": 0,
        }
        self.assertEqual(cartrack.compute_eta_minutes(trip), 60)

    def test_eta_handles_overnight_schedule(self):
        trip = {
            "plate_number": "GEN-0001",
            "departure_time": "11:00 PM",
            "arrival_time": "01:00 AM",
            "progress": 50,
            "delay_minutes": 0,
        }
        self.assertEqual(cartrack.compute_eta_minutes(trip), 60)

    def test_departure_is_checked_against_selected_ride_date(self):
        trip = {"departure_time": "09:00 AM"}
        now = datetime(2026, 4, 12, 10, 0)
        self.assertTrue(cartrack.trip_departure_passed(trip, date(2026, 4, 12), now))
        self.assertFalse(cartrack.trip_departure_passed(trip, date(2026, 4, 13), now))

    def test_cancellation_requires_pending_booking_within_window_and_before_departure(self):
        now_utc = datetime(2026, 4, 12, 8, 0, tzinfo=timezone.utc)
        now_local = datetime(2026, 4, 12, 8, 0)
        booking = {
            "status": "Pending",
            "trip_status": "On Time",
            "booked_at": (now_utc - timedelta(minutes=29)).replace(tzinfo=None).isoformat(sep=" "),
            "ride_date": "2026-04-12",
            "departure_time": "10:00 AM",
        }
        self.assertTrue(cartrack.booking_cancellation_available(booking, now_utc, now_local))

        booking["booked_at"] = (now_utc - timedelta(minutes=30)).replace(tzinfo=None).isoformat(sep=" ")
        self.assertFalse(cartrack.booking_cancellation_available(booking, now_utc, now_local))

        booking["booked_at"] = (now_utc - timedelta(minutes=5)).replace(tzinfo=None).isoformat(sep=" ")
        booking["departure_time"] = "07:00 AM"
        self.assertFalse(cartrack.booking_cancellation_available(booking, now_utc, now_local))

        booking["departure_time"] = "10:00 AM"
        booking["status"] = "Confirmed"
        self.assertFalse(cartrack.booking_cancellation_available(booking, now_utc, now_local))


if __name__ == "__main__":
    unittest.main()
