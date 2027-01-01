import json
from pathlib import Path

from trackable.database.repository import import_batch
from trackable.pipelines.validation import validate_message


def import_demo(conn):
    fixture = Path(__file__).with_name("demo.json")
    messages = json.loads(fixture.read_text(encoding="utf-8"))
    # Pass rejected records through as None so the scan counts every attempted import.
    return import_batch(conn, "demo@example.com", map(validate_message, messages))
