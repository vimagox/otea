"""The SQLite working store of a watch folder."""
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY,
    key TEXT UNIQUE NOT NULL,
    source TEXT NOT NULL,
    kind TEXT NOT NULL,
    url TEXT,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    published TEXT,
    collected TEXT NOT NULL,
    processed INTEGER NOT NULL DEFAULT 0
);
-- Kept items. fields holds the instance's own fields as a JSON object; record is the id of
-- the last finding record written for the item, if any.
CREATE TABLE IF NOT EXISTS findings (
    item_id INTEGER PRIMARY KEY REFERENCES items(id),
    fields TEXT NOT NULL,
    record TEXT
);
"""


def connect(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


def add_item(db, *, key, source, kind, url, title, body, published, collected):
    """Insert an item unless its key is already stored. Returns True when new."""
    cur = db.execute(
        "INSERT OR IGNORE INTO items (key, source, kind, url, title, body, published, collected)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (key, source, kind, url, title, body, published, collected),
    )
    return cur.rowcount == 1
