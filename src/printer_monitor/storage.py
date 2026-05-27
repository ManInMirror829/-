from __future__ import annotations

import datetime as dt
import re
import sqlite3
import threading
from pathlib import Path

from .models import PrinterReading


def now_iso() -> str:
    return dt.datetime.now().replace(microsecond=0).isoformat(sep=" ")


class Storage:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._write_lock = threading.Lock()

    def init(self) -> None:
        with self.connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=10000")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS printers (
                    ip TEXT PRIMARY KEY,
                    hostname TEXT,
                    description TEXT,
                    brand TEXT,
                    model TEXT,
                    note TEXT NOT NULL DEFAULT '',
                    managed INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'unknown',
                    last_seen_at TEXT,
                    last_error TEXT,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS supplies (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    printer_ip TEXT NOT NULL,
                    supply_key TEXT NOT NULL,
                    name TEXT NOT NULL,
                    capacity INTEGER,
                    current_level INTEGER,
                    percentage REAL,
                    status TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(printer_ip, supply_key)
                );

                CREATE TABLE IF NOT EXISTS readings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    printer_ip TEXT NOT NULL,
                    supply_key TEXT NOT NULL,
                    name TEXT NOT NULL,
                    percentage REAL,
                    raw_level INTEGER,
                    collected_at TEXT NOT NULL
                );
                """
            )
            self._ensure_column(conn, "printers", "note", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "printers", "managed", "INTEGER NOT NULL DEFAULT 0")
            conn.execute("UPDATE printers SET managed = 1 WHERE status = 'online'")

    def _ensure_column(self, conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    def save_success(self, reading: PrinterReading, collected_at: str) -> None:
        timestamp = now_iso()
        with self._write_lock, self.connect() as conn:
            conn.execute(
                """
                INSERT INTO printers(ip, hostname, description, brand, model, managed, status, last_seen_at, last_error, updated_at)
                VALUES(?, ?, ?, ?, ?, 1, 'online', ?, ?, ?)
                ON CONFLICT(ip) DO UPDATE SET
                    hostname=excluded.hostname,
                    description=excluded.description,
                    brand=excluded.brand,
                    model=excluded.model,
                    managed=1,
                    status='online',
                    last_seen_at=excluded.last_seen_at,
                    last_error=excluded.last_error,
                    updated_at=excluded.updated_at
                """,
                (
                    reading.ip,
                    reading.hostname,
                    reading.description,
                    reading.brand,
                    reading.model,
                    collected_at,
                    reading.error_info[:500] or None,
                    timestamp,
                ),
            )

            for supply in reading.supplies:
                conn.execute(
                    """
                    INSERT INTO supplies(printer_ip, supply_key, name, capacity, current_level, percentage, status, updated_at)
                    VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(printer_ip, supply_key) DO UPDATE SET
                        name=excluded.name,
                        capacity=excluded.capacity,
                        current_level=excluded.current_level,
                        percentage=excluded.percentage,
                        status=excluded.status,
                        updated_at=excluded.updated_at
                    """,
                    (
                        reading.ip,
                        supply.key,
                        supply.name,
                        supply.capacity,
                        supply.current_level,
                        supply.percentage,
                        supply.status,
                        timestamp,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO readings(printer_ip, supply_key, name, percentage, raw_level, collected_at)
                    VALUES(?, ?, ?, ?, ?, ?)
                    """,
                    (
                        reading.ip,
                        supply.key,
                        supply.name,
                        supply.percentage,
                        supply.current_level,
                        collected_at,
                    ),
                )

    def save_failure(self, ip: str, error: str) -> None:
        timestamp = now_iso()
        with self._write_lock, self.connect() as conn:
            conn.execute(
                """
                INSERT INTO printers(ip, hostname, description, brand, model, managed, status, last_seen_at, last_error, updated_at)
                VALUES(?, '', '', '', '', 1, 'offline', NULL, ?, ?)
                ON CONFLICT(ip) DO UPDATE SET
                    status='offline',
                    last_error=excluded.last_error,
                    updated_at=excluded.updated_at
                """,
                (ip, error[:500], timestamp),
            )

    def save_warning(self, ip: str, warning: str) -> None:
        timestamp = now_iso()
        with self._write_lock, self.connect() as conn:
            conn.execute(
                """
                UPDATE printers
                SET last_error = ?, updated_at = ?
                WHERE ip = ?
                """,
                (warning[:500], timestamp, ip),
            )

    def dashboard(self) -> list[dict]:
        with self.connect() as conn:
            conn.row_factory = sqlite3.Row
            printers = [dict(row) for row in conn.execute("SELECT * FROM printers WHERE status = 'online' ORDER BY ip ASC")]
            for printer in printers:
                rows = conn.execute(
                    """
                    SELECT supply_key, name, capacity, current_level, percentage, status, updated_at
                    FROM supplies
                    WHERE printer_ip = ?
                    ORDER BY supply_key
                    """,
                    (printer["ip"],),
                ).fetchall()
                printer["supplies"] = [dict(row) for row in rows]
                normalize_dashboard_supplies(printer)
            return printers

    def managed_ips(self) -> list[str]:
        with self.connect() as conn:
            rows = conn.execute("SELECT ip FROM printers WHERE managed = 1 ORDER BY ip ASC").fetchall()
            return [row[0] for row in rows]

    def managed_ips_for_floor(self, floor: str) -> list[str]:
        prefix = f"10.90.{floor}.%"
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT ip FROM printers WHERE managed = 1 AND ip LIKE ? ORDER BY ip ASC",
                (prefix,),
            ).fetchall()
            return [row[0] for row in rows]

    def add_printer(self, ip: str) -> None:
        timestamp = now_iso()
        with self._write_lock, self.connect() as conn:
            conn.execute(
                """
                INSERT INTO printers(ip, hostname, description, brand, model, managed, status, updated_at)
                VALUES(?, '', '', '', '', 1, 'unknown', ?)
                ON CONFLICT(ip) DO UPDATE SET
                    managed=1,
                    updated_at=excluded.updated_at
                """,
                (ip, timestamp),
            )

    def save_note(self, ip: str, note: str) -> None:
        timestamp = now_iso()
        with self._write_lock, self.connect() as conn:
            conn.execute(
                """
                INSERT INTO printers(ip, hostname, description, brand, model, note, managed, status, updated_at)
                VALUES(?, '', '', '', '', ?, 1, 'unknown', ?)
                ON CONFLICT(ip) DO UPDATE SET
                    note=excluded.note,
                    managed=1,
                    updated_at=excluded.updated_at
                """,
                (ip, note[:300], timestamp),
            )

def normalize_dashboard_supplies(printer: dict) -> None:
    brand = str(printer.get("brand") or "").lower()
    if brand != "hp":
        return

    for supply in printer.get("supplies", []):
        if (
            supply.get("percentage") == 0
            and supply.get("capacity") == 100
            and supply.get("current_level") == 0
            and re.search(r"\b[A-Z]{1,3}\d{2,5}[A-Z]\b", str(supply.get("name") or ""), flags=re.IGNORECASE)
        ):
            supply["percentage"] = None
            supply["status"] = "unknown"
