"""Quick DB ping."""
from lib import db
try:
    print("Connecting...")
    print(db.ping())
    print("OK")
except Exception as e:
    print(f"ERROR: {type(e).__name__}: {e}")
