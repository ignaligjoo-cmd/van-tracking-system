"""Production entry point used by Gunicorn on Railway."""
from app import app, start_tracking_simulation
from database import init_db

# Railway attaches its persistent Volume before the service command starts.
# Initialize/copy the database only now, after that Volume is available.
init_db()
start_tracking_simulation()
