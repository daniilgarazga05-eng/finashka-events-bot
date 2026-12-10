"""Export published events to the JSON file used by the static GitHub Pages app."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path


HERE = Path(__file__).resolve().parent
DATABASE = HERE.parent / "events.sqlite3"
OUTPUT = HERE / "events.json"
FIELDS = (
    "id",
    "title",
    "starts_at",
    "ends_at",
    "location",
    "description",
    "photo_url",
    "registration_url",
    "registration_label",
    "action_url",
    "action_label",
    "contact_name",
    "contact_url",
    "source_url",
    "recap",
    "speakers",
    "recommendation",
)


def main() -> None:
    if not DATABASE.exists():
        raise SystemExit(f"Database not found: {DATABASE}")

    with sqlite3.connect(DATABASE) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute(
            "SELECT " + ", ".join(FIELDS) + " FROM events "
            "WHERE status='published' ORDER BY starts_at"
        ).fetchall()

    events = []
    for row in rows:
        event = dict(row)
        poster = event.pop("photo_url")
        if poster and poster.startswith("/"):
            poster = poster.lstrip("/")
        event["poster_url"] = poster
        events.append(event)

    OUTPUT.write_text(
        json.dumps({"events": events}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"Exported {len(events)} published events to {OUTPUT}")


if __name__ == "__main__":
    main()
