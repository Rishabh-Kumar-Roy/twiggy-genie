"""SQLite storage layer for Twiggy Genie.

One small database file, stdlib sqlite3 only. The restaurant/dish dataset
shipped in ``data/`` is seeded on first start; users, carts, orders and
conversation state live in the same file. Keeping this layer tiny is
deliberate: every table can be explained in the walkthrough.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"


def db_path() -> Path:
    raw = os.environ.get("TWIGGY_DB_PATH") or os.environ.get("DATABASE_PATH")
    if raw:
        return Path(raw)
    return DATA_DIR / "twiggy.db"


def connect() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    address TEXT NOT NULL DEFAULT '',
    city TEXT NOT NULL DEFAULT 'Bengaluru',
    lat REAL,
    lng REAL,
    diet TEXT NOT NULL DEFAULT 'nonveg',
    allergens TEXT NOT NULL DEFAULT '[]',
    monthly_budget REAL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS tokens (
    token_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    created_at REAL NOT NULL,
    expires_at REAL,
    revoked_at REAL
);
CREATE TABLE IF NOT EXISTS restaurants (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    city TEXT NOT NULL,
    cuisine TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    lat REAL NOT NULL,
    lng REAL NOT NULL,
    rating REAL NOT NULL,
    open_hours TEXT NOT NULL DEFAULT '',
    is_open INTEGER NOT NULL DEFAULT 1,
    price_band INTEGER NOT NULL DEFAULT 2
);
CREATE TABLE IF NOT EXISTS dishes (
    id TEXT PRIMARY KEY,
    restaurant_id TEXT NOT NULL REFERENCES restaurants(id),
    name TEXT NOT NULL,
    veg_type TEXT NOT NULL,
    jain_friendly INTEGER NOT NULL DEFAULT 0,
    spice_level INTEGER NOT NULL DEFAULT 1,
    allergens TEXT NOT NULL DEFAULT '[]',
    price REAL NOT NULL,
    prep_minutes INTEGER NOT NULL DEFAULT 15,
    rating REAL NOT NULL DEFAULT 4.0
);
CREATE INDEX IF NOT EXISTS idx_dishes_restaurant ON dishes(restaurant_id);
CREATE TABLE IF NOT EXISTS cart_items (
    user_id TEXT NOT NULL REFERENCES users(id),
    dish_id TEXT NOT NULL REFERENCES dishes(id),
    quantity INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (user_id, dish_id)
);
CREATE TABLE IF NOT EXISTS confirmations (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    cart_hash TEXT NOT NULL,
    preview TEXT NOT NULL,
    expires_at REAL NOT NULL,
    used_at REAL,
    budget_ack_at REAL,
    order_id TEXT,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS orders (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    confirmation_id TEXT,
    items TEXT NOT NULL,
    subtotal REAL NOT NULL,
    delivery_fee REAL NOT NULL,
    taxes REAL NOT NULL,
    total REAL NOT NULL,
    eta_minutes INTEGER NOT NULL,
    address TEXT NOT NULL DEFAULT '',
    city TEXT NOT NULL DEFAULT '',
    manual_stage INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS conversations (
    user_id TEXT PRIMARY KEY REFERENCES users(id),
    state TEXT NOT NULL DEFAULT '{}',
    updated_at REAL NOT NULL
);
"""


def _migrate(conn: sqlite3.Connection) -> None:
    """Additive migrations for databases created by older builds.

    Token expiry/revocation and the budget-acknowledgement timestamp were
    added after first deploy; existing rows keep working (legacy tokens
    get an expiry of created_at + 7 days, matching new-token TTL).
    """
    token_cols = {row[1] for row in conn.execute("PRAGMA table_info(tokens)")}
    if "expires_at" not in token_cols:
        conn.execute("ALTER TABLE tokens ADD COLUMN expires_at REAL")
    if "revoked_at" not in token_cols:
        conn.execute("ALTER TABLE tokens ADD COLUMN revoked_at REAL")
    conn.execute(
        "UPDATE tokens SET expires_at = created_at + ? WHERE expires_at IS NULL",
        (7 * 24 * 3600,),
    )
    conf_cols = {row[1] for row in conn.execute("PRAGMA table_info(confirmations)")}
    if "budget_ack_at" not in conf_cols:
        conn.execute("ALTER TABLE confirmations ADD COLUMN budget_ack_at REAL")
    conn.commit()


def init_db() -> None:
    conn = connect()
    try:
        conn.executescript(SCHEMA)
        conn.commit()
        _migrate(conn)
        _seed_dataset(conn)
        _seed_demo_user(conn)
    finally:
        conn.close()


def _seed_dataset(conn: sqlite3.Connection) -> None:
    count = conn.execute("SELECT COUNT(*) FROM restaurants").fetchone()[0]
    if count:
        return
    restaurants = json.loads((DATA_DIR / "restaurants.json").read_text())
    dishes = json.loads((DATA_DIR / "dishes.json").read_text())
    conn.executemany(
        """INSERT INTO restaurants
           (id, name, city, cuisine, description, lat, lng, rating, open_hours, is_open, price_band)
           VALUES (:id, :name, :city, :cuisine, :description, :lat, :lng, :rating, :open_hours, :is_open, :price_band)""",
        [{**r, "is_open": 1 if r["is_open"] else 0} for r in restaurants],
    )
    conn.executemany(
        """INSERT INTO dishes
           (id, restaurant_id, name, veg_type, jain_friendly, spice_level, allergens, price, prep_minutes, rating)
           VALUES (:id, :restaurant_id, :name, :veg_type, :jain_friendly, :spice_level, :allergens, :price, :prep_minutes, :rating)""",
        [
            {
                **d,
                "jain_friendly": 1 if d["jain_friendly"] else 0,
                "allergens": json.dumps(d["allergens"]),
            }
            for d in dishes
        ],
    )
    conn.commit()


def _seed_demo_user(conn: sqlite3.Connection) -> None:
    # Imported here to avoid a circular import (services imports db).
    from .services import hash_password

    email = os.environ.get("DEMO_EMAIL", "demo@twiggygenie.app")
    password = os.environ.get("DEMO_PASSWORD", "demo1234")
    existing = conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
    if existing:
        return
    conn.execute(
        """INSERT INTO users
           (id, name, email, password_hash, address, city, lat, lng, diet, allergens, monthly_budget, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            "user-demo",
            "Demo User",
            email,
            hash_password(password),
            "Baner, Pune",
            "Pune",
            18.559,
            73.7868,
            "nonveg",
            json.dumps(["peanut"]),
            600,
            time.time(),
        ),
    )
    conn.commit()


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"
