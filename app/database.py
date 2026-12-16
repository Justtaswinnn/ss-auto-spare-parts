"""SQLite persistence layer for SS AUTO SPARE PARTS."""

import base64
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
from datetime import datetime
from functools import lru_cache
import hashlib
import hmac
import math
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import sys
import threading
from typing import Any, Iterator
import uuid

from app.config import (
    APP_VERSION,
    BACKUP_DIR,
    DB_PATH,
    DEFAULT_SETTINGS,
    SYNCABLE_SETTINGS_KEYS,
    SYNCABLE_STORE_SETTINGS_KEYS,
)
from app.models import (
    CartItem,
    Invoice,
    InvoiceItem,
    Part,
    ProfitResetRecord,
    StockMovement,
)


_SECRET_SETTINGS_KEYS = ("sync_github_token", "github_token")
_DPAPI_PREFIX = "dpapi:"


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_byte)),
    ]


def _protect_secret(plaintext: str) -> str:
    """Encrypt a local credential at rest using Windows DPAPI when available."""
    raw = str(plaintext or "")
    if not raw or raw.startswith(_DPAPI_PREFIX) or sys.platform != "win32":
        return raw
    try:
        data = raw.encode("utf-8")
        buf = ctypes.create_string_buffer(data, len(data))
        in_blob = _DATA_BLOB(
            len(data),
            ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)),
        )
        out_blob = _DATA_BLOB()
        ok = ctypes.windll.crypt32.CryptProtectData(
            ctypes.byref(in_blob),
            None,
            None,
            None,
            None,
            0,
            ctypes.byref(out_blob),
        )
        if not ok:
            return raw
        try:
            encrypted = ctypes.string_at(out_blob.pbData, out_blob.cbData)
            return _DPAPI_PREFIX + base64.b64encode(encrypted).decode("ascii")
        finally:
            ctypes.windll.kernel32.LocalFree(out_blob.pbData)
    except Exception:
        return raw


@lru_cache(maxsize=64)
def _unprotect_secret(stored: str) -> str:
    """Decrypt a DPAPI-protected credential (falls back cleanly for legacy plaintext)."""
    raw = str(stored or "")
    if not raw.startswith(_DPAPI_PREFIX):
        return raw
    if sys.platform != "win32":
        return ""
    try:
        encrypted = base64.b64decode(raw[len(_DPAPI_PREFIX) :].encode("ascii"))
        buf = ctypes.create_string_buffer(encrypted, len(encrypted))
        in_blob = _DATA_BLOB(
            len(encrypted),
            ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)),
        )
        out_blob = _DATA_BLOB()
        ok = ctypes.windll.crypt32.CryptUnprotectData(
            ctypes.byref(in_blob),
            None,
            None,
            None,
            None,
            0,
            ctypes.byref(out_blob),
        )
        if not ok:
            return ""
        try:
            return ctypes.string_at(out_blob.pbData, out_blob.cbData).decode("utf-8")
        finally:
            ctypes.windll.kernel32.LocalFree(out_blob.pbData)
    except Exception:
        return ""


class DatabaseManager:
    """Handles all SQLite database operations with transactional safety."""

    def __init__(self, db_path: Path | str = DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._db_lock = threading.RLock()
        self._write_epoch = 0
        self._settings_cache: tuple[int, dict[str, str]] | None = None
        self._init_schema()
        self._seed_default_settings()

    @property
    def write_epoch(self) -> int:
        """Monotonic counter incremented whenever a write transaction commits."""
        return self._write_epoch

    @contextmanager
    def _read_connect(self) -> Iterator[sqlite3.Connection]:
        """Open a non-blocking read-only WAL connection for concurrent UI queries."""
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 15000")
        conn.execute("PRAGMA query_only = ON")
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with self._db_lock:
            conn = sqlite3.connect(self.db_path, timeout=15.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 15000")
            conn.execute("PRAGMA foreign_keys = ON")
            try:
                before_changes = conn.total_changes
                yield conn
                conn.commit()
                if conn.total_changes > before_changes:
                    self._write_epoch += 1
                    self._settings_cache = None
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS parts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    barcode TEXT UNIQUE,
                    part_number TEXT DEFAULT '',
                    name TEXT NOT NULL,
                    category TEXT DEFAULT 'General',
                    brand TEXT DEFAULT '',
                    vehicle_compatibility TEXT DEFAULT '',
                    rack_location TEXT DEFAULT '',
                    cost_price REAL NOT NULL DEFAULT 0.0,
                    mrp REAL NOT NULL DEFAULT 0.0,
                    selling_price REAL NOT NULL DEFAULT 0.0,
                    quantity INTEGER NOT NULL DEFAULT 0,
                    min_stock INTEGER NOT NULL DEFAULT 2,
                    notes TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    is_new INTEGER NOT NULL DEFAULT 0
                );

                CREATE INDEX IF NOT EXISTS idx_parts_barcode ON parts(barcode);
                CREATE INDEX IF NOT EXISTS idx_parts_part_number ON parts(part_number);
                CREATE INDEX IF NOT EXISTS idx_parts_name ON parts(name);

                CREATE TABLE IF NOT EXISTS stock_movements (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    part_id INTEGER NOT NULL,
                    movement_type TEXT NOT NULL,
                    quantity_change INTEGER NOT NULL,
                    quantity_after INTEGER NOT NULL,
                    reference TEXT DEFAULT '',
                    note TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (part_id) REFERENCES parts(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS invoices (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    invoice_number TEXT NOT NULL UNIQUE,
                    customer_name TEXT DEFAULT 'Walk-in Customer',
                    customer_phone TEXT DEFAULT '',
                    vehicle_info TEXT DEFAULT '',
                    subtotal REAL NOT NULL DEFAULT 0.0,
                    discount_amount REAL NOT NULL DEFAULT 0.0,
                    tax_percent REAL NOT NULL DEFAULT 0.0,
                    tax_amount REAL NOT NULL DEFAULT 0.0,
                    grand_total REAL NOT NULL DEFAULT 0.0,
                    payment_method TEXT DEFAULT 'Cash',
                    notes TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS invoice_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    invoice_id INTEGER NOT NULL,
                    part_id INTEGER,
                    barcode TEXT DEFAULT '',
                    part_number TEXT DEFAULT '',
                    part_name TEXT NOT NULL,
                    quantity INTEGER NOT NULL,
                    unit_price REAL NOT NULL,
                    discount_percent REAL NOT NULL DEFAULT 0.0,
                    line_total REAL NOT NULL,
                    cost_price REAL NOT NULL DEFAULT 0.0,
                    mrp REAL NOT NULL DEFAULT 0.0,
                    FOREIGN KEY (invoice_id) REFERENCES invoices(id) ON DELETE CASCADE,
                    FOREIGN KEY (part_id) REFERENCES parts(id) ON DELETE SET NULL
                );

                CREATE TABLE IF NOT EXISTS profit_resets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    reset_at TEXT NOT NULL,
                    previous_profit REAL NOT NULL DEFAULT 0.0,
                    note TEXT DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS update_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    from_version TEXT NOT NULL,
                    to_version TEXT NOT NULL,
                    source_type TEXT NOT NULL,
                    source_detail TEXT DEFAULT '',
                    backup_path TEXT DEFAULT '',
                    applied_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sync_tombstones (
                    entity_type TEXT NOT NULL,
                    sync_uuid TEXT NOT NULL,
                    deleted_at TEXT NOT NULL,
                    PRIMARY KEY (entity_type, sync_uuid)
                );
                """
            )
            cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(invoice_items)").fetchall()
            }
            if "cost_price" not in cols:
                conn.execute(
                    "ALTER TABLE invoice_items ADD COLUMN cost_price REAL NOT NULL DEFAULT 0.0"
                )
                conn.execute(
                    """
                    UPDATE invoice_items
                    SET cost_price = COALESCE(
                        (SELECT cost_price FROM parts WHERE parts.id = invoice_items.part_id),
                        0.0
                    )
                    """
                )
            part_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(parts)").fetchall()
            }
            if "mrp" not in part_cols:
                conn.execute(
                    "ALTER TABLE parts ADD COLUMN mrp REAL NOT NULL DEFAULT 0.0"
                )
                # Legacy DBs stored MRP in cost_price before a separate mrp column existed
                conn.execute(
                    """
                    UPDATE parts
                    SET mrp = cost_price, cost_price = 0.0
                    WHERE cost_price > selling_price
                    """
                )
            if "mrp" not in cols:
                conn.execute(
                    "ALTER TABLE invoice_items ADD COLUMN mrp REAL NOT NULL DEFAULT 0.0"
                )
                conn.execute(
                    """
                    UPDATE invoice_items
                    SET mrp = cost_price, cost_price = 0.0
                    WHERE quantity > 0 AND cost_price > unit_price
                    """
                )
                conn.execute(
                    """
                    UPDATE invoice_items
                    SET mrp = COALESCE(
                        (SELECT CASE WHEN mrp > 0 THEN mrp ELSE 0.0 END FROM parts WHERE parts.id = invoice_items.part_id),
                        0.0
                    )
                    WHERE mrp <= 0.0
                    """
                )
            if "is_new" not in part_cols:
                conn.execute(
                    "ALTER TABLE parts ADD COLUMN is_new INTEGER NOT NULL DEFAULT 0"
                )
            self._ensure_sync_columns(conn)

    @staticmethod
    def _new_sync_uuid() -> str:
        return uuid.uuid4().hex

    def _ensure_sync_columns(self, conn: sqlite3.Connection) -> None:
        """Add and backfill stable sync_uuid columns for multi-PC synchronization."""
        for table in ("parts", "stock_movements", "invoices", "profit_resets"):
            existing_cols = {
                row["name"]
                for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
            }
            if "sync_uuid" not in existing_cols:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN sync_uuid TEXT DEFAULT ''")
            missing = conn.execute(
                f"SELECT id FROM {table} WHERE sync_uuid IS NULL OR TRIM(sync_uuid) = ''"
            ).fetchall()
            for row in missing:
                conn.execute(
                    f"UPDATE {table} SET sync_uuid = ? WHERE id = ?",
                    (self._new_sync_uuid(), row["id"]),
                )
            conn.execute(
                f"CREATE UNIQUE INDEX IF NOT EXISTS idx_{table}_sync_uuid ON {table}(sync_uuid)"
            )

    def _seed_default_settings(self) -> None:
        with self._connect() as conn:
            migrated = conn.execute(
                "SELECT value FROM settings WHERE key = 'sync_instant_migrated_v12'"
            ).fetchone()
            for key, value in DEFAULT_SETTINGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                    (key, value),
                )
            if migrated is None:
                conn.execute(
                    "UPDATE settings SET value = '1' WHERE key = 'sync_auto_enabled'"
                )
                conn.execute(
                    "UPDATE settings SET value = '3' WHERE key = 'sync_interval_seconds'"
                )
                conn.execute(
                    "INSERT OR REPLACE INTO settings (key, value) VALUES ('sync_instant_migrated_v12', '1')"
                )
            default_manifest = DEFAULT_SETTINGS.get("update_manifest_url", "")
            if default_manifest:
                conn.execute(
                    "UPDATE settings SET value = ? WHERE key = 'update_manifest_url' AND TRIM(value) = ''",
                    (default_manifest,),
                )
            defaults_if_blank = {
                "sync_device_id": self._new_sync_uuid()[:8].upper(),
                "sync_device_name": (socket.gethostname() or "Store PC").strip(),
            }
            for key, fallback_val in defaults_if_blank.items():
                conn.execute(
                    "UPDATE settings SET value = ? WHERE key = ? AND TRIM(value) = ''",
                    (fallback_val, key),
                )
            store_ts_row = conn.execute(
                "SELECT value FROM settings WHERE key = 'store_settings_updated_at'"
            ).fetchone()
            store_ts = str(store_ts_row["value"]).strip() if store_ts_row else ""
            for key in SYNCABLE_SETTINGS_KEYS:
                ts_key = f"sync_setting_ts_{key}"
                has_ts = conn.execute(
                    "SELECT value FROM settings WHERE key = ?", (ts_key,)
                ).fetchone()
                if has_ts is not None and str(has_ts["value"]).strip():
                    continue
                if key in SYNCABLE_STORE_SETTINGS_KEYS and store_ts:
                    conn.execute(
                        "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                        (ts_key, store_ts),
                    )
                else:
                    val_row = conn.execute(
                        "SELECT value FROM settings WHERE key = ?", (key,)
                    ).fetchone()
                    cur_val = str(val_row["value"]) if val_row else DEFAULT_SETTINGS.get(key, "")
                    if cur_val != DEFAULT_SETTINGS.get(key, ""):
                        conn.execute(
                            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                            (ts_key, "1970-01-01 00:00:01"),
                        )
            # Upgrade any legacy plaintext PAT tokens to DPAPI-protected storage
            for sec_key in _SECRET_SETTINGS_KEYS:
                sec_row = conn.execute(
                    "SELECT value FROM settings WHERE key = ?", (sec_key,)
                ).fetchone()
                if sec_row:
                    sec_val = str(sec_row["value"] or "")
                    if sec_val and not sec_val.startswith(_DPAPI_PREFIX):
                        protected = _protect_secret(sec_val)
                        if protected != sec_val:
                            conn.execute(
                                "UPDATE settings SET value = ? WHERE key = ?",
                                (protected, sec_key),
                            )

    @staticmethod
    def _now_iso() -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    @staticmethod
    def _row_to_part(row: sqlite3.Row) -> Part:
        return Part(
            id=row["id"],
            barcode=row["barcode"] or "",
            part_number=row["part_number"] or "",
            name=row["name"],
            category=row["category"] or "General",
            brand=row["brand"] or "",
            vehicle_compatibility=row["vehicle_compatibility"] or "",
            rack_location=row["rack_location"] or "",
            cost_price=float(row["cost_price"]),
            mrp=float(row["mrp"]) if "mrp" in row.keys() else 0.0,
            selling_price=float(row["selling_price"]),
            quantity=int(row["quantity"]),
            min_stock=int(row["min_stock"]),
            notes=row["notes"] or "",
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            is_new=bool(row["is_new"]) if "is_new" in row.keys() else False,
        )

    # ---- Settings ----

    def get_settings(self) -> dict[str, str]:
        cached = self._settings_cache
        epoch_before = self._write_epoch
        if cached is not None and cached[0] == epoch_before:
            return dict(cached[1])
        with self._read_connect() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        merged = dict(DEFAULT_SETTINGS)
        for row in rows:
            key = str(row["key"])
            val = str(row["value"])
            merged[key] = _unprotect_secret(val) if key in _SECRET_SETTINGS_KEYS else val
        if self._write_epoch == epoch_before:
            self._settings_cache = (epoch_before, merged)
        return dict(merged)

    def get_setting(self, key: str, default: str = "") -> str:
        return self.get_settings().get(key, default)

    def update_settings(self, updates: dict[str, str]) -> None:
        if not updates:
            return
        now = self._now_iso()
        raw_updates = {k: str(v) for k, v in updates.items()}
        keys_present = list(raw_updates.keys())
        with self._connect() as conn:
            placeholders = ",".join("?" for _ in keys_present)
            existing_rows = conn.execute(
                f"SELECT key, value FROM settings WHERE key IN ({placeholders})",
                keys_present,
            ).fetchall()
            existing_map = {str(r["key"]): str(r["value"]) for r in existing_rows}

            payload: dict[str, str] = {}
            changed_syncable: list[str] = []
            for key, raw_val in raw_updates.items():
                has_existing = key in existing_map
                old_stored = existing_map.get(key, "")
                if key in _SECRET_SETTINGS_KEYS:
                    if (
                        has_existing
                        and _unprotect_secret(old_stored) == raw_val
                        and (
                            not raw_val
                            or old_stored.startswith(_DPAPI_PREFIX)
                            or sys.platform != "win32"
                        )
                    ):
                        continue
                    new_stored = _protect_secret(raw_val)
                else:
                    if has_existing and old_stored == raw_val:
                        continue
                    new_stored = raw_val
                    old_logical = (
                        old_stored if has_existing else DEFAULT_SETTINGS.get(key, "")
                    )
                    if key in SYNCABLE_SETTINGS_KEYS and new_stored != old_logical:
                        changed_syncable.append(key)
                if key in SYNCABLE_SETTINGS_KEYS and not has_existing:
                    if new_stored != DEFAULT_SETTINGS.get(key, "") and key not in changed_syncable:
                        changed_syncable.append(key)
                payload[key] = new_stored

            if not payload and not changed_syncable:
                return

            if (
                any(k in SYNCABLE_STORE_SETTINGS_KEYS for k in changed_syncable)
                and "store_settings_updated_at" not in payload
            ):
                payload["store_settings_updated_at"] = now

            for key in changed_syncable:
                ts_key = f"sync_setting_ts_{key}"
                if ts_key not in payload:
                    payload[ts_key] = now

            for key, value in payload.items():
                conn.execute(
                    """
                    INSERT INTO settings (key, value) VALUES (?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (key, value),
                )

    @staticmethod
    def _record_tombstone(
        conn: sqlite3.Connection,
        entity_type: str,
        sync_uuid: str,
        deleted_at: str,
    ) -> None:
        cleaned = (sync_uuid or "").strip()
        if not cleaned:
            return
        conn.execute(
            """
            INSERT INTO sync_tombstones (entity_type, sync_uuid, deleted_at)
            VALUES (?, ?, ?)
            ON CONFLICT(entity_type, sync_uuid) DO UPDATE SET
                deleted_at = CASE
                    WHEN excluded.deleted_at > sync_tombstones.deleted_at THEN excluded.deleted_at
                    ELSE sync_tombstones.deleted_at
                END
            """,
            (entity_type, cleaned, deleted_at),
        )

    # ---- Parts CRUD ----

    @staticmethod
    def _normalize_barcode(barcode: str) -> str | None:
        cleaned = (barcode or "").strip()
        return cleaned if cleaned else None

    @staticmethod
    def _validate_part_fields(part: Part) -> None:
        if not (part.name or "").strip():
            raise ValueError("Part name is required.")
        for label, val in (
            ("Cost price", part.cost_price),
            ("MRP", part.mrp),
            ("Selling price", part.selling_price),
        ):
            fval = float(val)
            if not math.isfinite(fval) or fval < 0.0:
                raise ValueError(f"{label} cannot be negative.")
        if float(part.mrp) > 0.0 and float(part.selling_price) > float(part.mrp) + 1e-9:
            raise ValueError(
                f"Selling price ({float(part.selling_price):.2f}) cannot exceed MRP ({float(part.mrp):.2f})."
            )
        if int(part.quantity) < 0:
            raise ValueError("Stock quantity cannot be negative.")
        if int(part.min_stock) < 0:
            raise ValueError("Minimum stock cannot be negative.")

    def _insert_part_in_conn(
        self, conn: sqlite3.Connection, part: Part, now: str, mark_new: bool = True
    ) -> int:
        self._validate_part_fields(part)
        barcode_val = self._normalize_barcode(part.barcode)
        part_uuid = self._new_sync_uuid()
        is_new_flag = 1 if (mark_new or part.is_new) else 0
        cursor = conn.execute(
            """
            INSERT INTO parts (
                barcode, part_number, name, category, brand,
                vehicle_compatibility, rack_location, cost_price, mrp,
                selling_price, quantity, min_stock, notes, created_at, updated_at, sync_uuid, is_new
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                barcode_val,
                part.part_number.strip(),
                part.name.strip(),
                part.category.strip() or "General",
                part.brand.strip(),
                part.vehicle_compatibility.strip(),
                part.rack_location.strip(),
                float(part.cost_price),
                float(part.mrp),
                float(part.selling_price),
                int(part.quantity),
                int(part.min_stock),
                part.notes.strip(),
                now,
                now,
                part_uuid,
                is_new_flag,
            ),
        )
        part_id = int(cursor.lastrowid)
        if part.quantity != 0:
            conn.execute(
                """
                INSERT INTO stock_movements (
                    part_id, movement_type, quantity_change, quantity_after,
                    reference, note, created_at, sync_uuid
                )
                VALUES (?, 'IN', ?, ?, 'INITIAL', 'Initial stock entry', ?, ?)
                """,
                (part_id, int(part.quantity), int(part.quantity), now, self._new_sync_uuid()),
            )
        return part_id

    def _update_part_in_conn(self, conn: sqlite3.Connection, part: Part, now: str) -> None:
        if part.id is None:
            raise ValueError("Part ID is required for update.")
        self._validate_part_fields(part)
        barcode_val = self._normalize_barcode(part.barcode)
        existing = conn.execute("SELECT quantity FROM parts WHERE id = ?", (part.id,)).fetchone()
        if existing is None:
            raise ValueError(f"Part ID {part.id} does not exist.")
        old_qty = int(existing["quantity"])
        new_qty = int(part.quantity)
        conn.execute(
            """
            UPDATE parts
            SET barcode = ?, part_number = ?, name = ?, category = ?, brand = ?,
                vehicle_compatibility = ?, rack_location = ?, cost_price = ?, mrp = ?,
                selling_price = ?, quantity = ?, min_stock = ?, notes = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                barcode_val,
                part.part_number.strip(),
                part.name.strip(),
                part.category.strip() or "General",
                part.brand.strip(),
                part.vehicle_compatibility.strip(),
                part.rack_location.strip(),
                float(part.cost_price),
                float(part.mrp),
                float(part.selling_price),
                new_qty,
                int(part.min_stock),
                part.notes.strip(),
                now,
                part.id,
            ),
        )
        if new_qty != old_qty:
            delta = new_qty - old_qty
            conn.execute(
                """
                INSERT INTO stock_movements (
                    part_id, movement_type, quantity_change, quantity_after,
                    reference, note, created_at, sync_uuid
                )
                VALUES (?, 'ADJUST', ?, ?, 'MANUAL_EDIT', 'Stock edited via part details', ?, ?)
                """,
                (part.id, delta, new_qty, now, self._new_sync_uuid()),
            )

    def add_part(self, part: Part, mark_new: bool = True) -> int:
        now = self._now_iso()
        with self._connect() as conn:
            return self._insert_part_in_conn(conn, part, now, mark_new=mark_new)

    def update_part(self, part: Part) -> None:
        now = self._now_iso()
        with self._connect() as conn:
            self._update_part_in_conn(conn, part, now)

    def import_parts_batch(self, parts: list[Part]) -> dict[str, int]:
        """Atomically import or update a batch of validated parts in one transaction."""
        now = self._now_iso()
        added = 0
        updated = 0
        with self._connect() as conn:
            for idx, part in enumerate(parts, start=1):
                try:
                    self._validate_part_fields(part)
                    bc = (part.barcode or "").strip()
                    pn = (part.part_number or "").strip()
                    existing_row = None
                    if bc:
                        existing_row = conn.execute(
                            "SELECT * FROM parts WHERE barcode = ? LIMIT 1",
                            (bc,),
                        ).fetchone()
                    elif pn:
                        existing_row = conn.execute(
                            "SELECT * FROM parts WHERE part_number = ? ORDER BY id ASC LIMIT 1",
                            (pn,),
                        ).fetchone()

                    if existing_row is not None:
                        existing_part = self._row_to_part(existing_row)
                        merged = Part(
                            id=existing_part.id,
                            barcode=bc or existing_part.barcode,
                            part_number=pn,
                            name=part.name,
                            category=part.category,
                            brand=part.brand,
                            vehicle_compatibility=part.vehicle_compatibility,
                            rack_location=part.rack_location,
                            cost_price=part.cost_price,
                            mrp=part.mrp,
                            selling_price=part.selling_price,
                            quantity=part.quantity,
                            min_stock=part.min_stock,
                            notes=part.notes,
                        )
                        self._update_part_in_conn(conn, merged, now)
                        updated += 1
                    else:
                        self._insert_part_in_conn(conn, part, now, mark_new=True)
                        added += 1
                except Exception as exc:
                    raise ValueError(f"Row {idx} ('{part.name}'): {exc}") from exc
        return {"added": added, "updated": updated}

    def delete_part(self, part_id: int) -> None:
        now = self._now_iso()
        with self._connect() as conn:
            row = conn.execute("SELECT sync_uuid FROM parts WHERE id = ?", (part_id,)).fetchone()
            conn.execute("DELETE FROM parts WHERE id = ?", (part_id,))
            if row is not None:
                self._record_tombstone(conn, "part", str(row["sync_uuid"] or ""), now)

    def delete_parts(self, part_ids: list[int]) -> int:
        """Delete multiple parts in a single transaction; returns count deleted."""
        unique_ids = [int(pid) for pid in dict.fromkeys(part_ids)]
        if not unique_ids:
            return 0
        placeholders = ",".join("?" for _ in unique_ids)
        now = self._now_iso()
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT sync_uuid FROM parts WHERE id IN ({placeholders})",
                unique_ids,
            ).fetchall()
            cursor = conn.execute(
                f"DELETE FROM parts WHERE id IN ({placeholders})",
                unique_ids,
            )
            for row in rows:
                self._record_tombstone(conn, "part", str(row["sync_uuid"] or ""), now)
            return int(cursor.rowcount)

    def get_part_by_id(self, part_id: int) -> Part | None:
        with self._read_connect() as conn:
            row = conn.execute("SELECT * FROM parts WHERE id = ?", (part_id,)).fetchone()
        return self._row_to_part(row) if row else None

    def get_part_by_barcode(self, code: str) -> Part | None:
        cleaned = (code or "").strip()
        if not cleaned:
            return None
        with self._read_connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM parts
                WHERE barcode = ? OR part_number = ?
                ORDER BY CASE WHEN barcode = ? THEN 0 ELSE 1 END, id ASC
                LIMIT 1
                """,
                (cleaned, cleaned, cleaned),
            ).fetchone()
        return self._row_to_part(row) if row else None

    def get_all_part_ids(self) -> set[int]:
        """Return the set of all existing part IDs using an index-only query."""
        with self._read_connect() as conn:
            rows = conn.execute("SELECT id FROM parts").fetchall()
        return {int(r["id"]) for r in rows}

    def list_parts(
        self,
        search: str = "",
        category: str = "All",
        low_stock_only: bool = False,
        new_only: bool = False,
    ) -> list[Part]:
        query = "SELECT * FROM parts WHERE 1=1"
        params: list[object] = []
        if search.strip():
            like = f"%{search.strip()}%"
            query += (
                " AND (barcode LIKE ? OR part_number LIKE ? OR name LIKE ?"
                " OR brand LIKE ? OR vehicle_compatibility LIKE ? OR rack_location LIKE ?)"
            )
            params.extend([like, like, like, like, like, like])
        if category and category != "All":
            query += " AND category = ?"
            params.append(category)
        if low_stock_only:
            query += " AND quantity <= min_stock"
        if new_only:
            query += " AND is_new = 1"
        query += " ORDER BY is_new DESC, name COLLATE NOCASE ASC"

        with self._read_connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [self._row_to_part(row) for row in rows]

    def count_new_parts(self) -> int:
        with self._read_connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM parts WHERE is_new = 1").fetchone()
        return int(row["cnt"] or 0)

    def mark_parts_seen(self, part_ids: list[int] | None = None) -> int:
        with self._connect() as conn:
            if part_ids is None:
                cur = conn.execute("UPDATE parts SET is_new = 0 WHERE is_new != 0")
                return int(cur.rowcount)
            unique_ids = [int(pid) for pid in dict.fromkeys(part_ids)]
            if not unique_ids:
                return 0
            placeholders = ",".join("?" for _ in unique_ids)
            cur = conn.execute(
                f"UPDATE parts SET is_new = 0 WHERE id IN ({placeholders}) AND is_new != 0",
                unique_ids,
            )
            return int(cur.rowcount)

    def get_categories(self) -> list[str]:
        with self._read_connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT category FROM parts WHERE category != '' ORDER BY category COLLATE NOCASE"
            ).fetchall()
        return [row["category"] for row in rows]

    def generate_unique_barcode(self, prefix: str = "SS") -> str:
        """Generate a unique store barcode like SS000001."""
        with self._read_connect() as conn:
            row = conn.execute("SELECT COALESCE(MAX(id), 0) + 1 AS next_id FROM parts").fetchone()
            counter = int(row["next_id"])
            while True:
                candidate = f"{prefix}{counter:06d}"
                exists = conn.execute(
                    "SELECT 1 FROM parts WHERE barcode = ?", (candidate,)
                ).fetchone()
                if exists is None:
                    return candidate
                counter += 1

    # ---- Stock Adjustment ----

    def adjust_stock(
        self,
        part_id: int,
        delta: int,
        movement_type: str = "ADJUST",
        reference: str = "",
        note: str = "",
    ) -> Part:
        if delta == 0:
            part = self.get_part_by_id(part_id)
            if part is None:
                raise ValueError(f"Part ID {part_id} not found.")
            return part

        now = self._now_iso()
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM parts WHERE id = ?", (part_id,)).fetchone()
            if row is None:
                raise ValueError(f"Part ID {part_id} not found.")
            current_qty = int(row["quantity"])
            new_qty = current_qty + int(delta)
            if new_qty < 0:
                raise ValueError(
                    f"Insufficient stock for '{row['name']}': available {current_qty}, requested reduction {abs(delta)}."
                )
            conn.execute(
                "UPDATE parts SET quantity = ?, updated_at = ? WHERE id = ?",
                (new_qty, now, part_id),
            )
            conn.execute(
                """
                INSERT INTO stock_movements (
                    part_id, movement_type, quantity_change, quantity_after,
                    reference, note, created_at, sync_uuid
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (part_id, movement_type, int(delta), new_qty, reference, note, now, self._new_sync_uuid()),
            )
            updated = conn.execute("SELECT * FROM parts WHERE id = ?", (part_id,)).fetchone()
        return self._row_to_part(updated)

    def bulk_adjust_stock(
        self,
        part_ids: list[int],
        delta: int,
        movement_type: str = "ADJUST",
        reference: str = "",
        note: str = "",
    ) -> list[Part]:
        """Atomically adjust stock for multiple parts; rolls back if any part lacks stock."""
        unique_ids = [int(pid) for pid in dict.fromkeys(part_ids)]
        if not unique_ids or delta == 0:
            return []

        now = self._now_iso()
        updated_parts: list[Part] = []
        with self._connect() as conn:
            for pid in unique_ids:
                row = conn.execute("SELECT * FROM parts WHERE id = ?", (pid,)).fetchone()
                if row is None:
                    raise ValueError(f"Part ID {pid} not found.")
                current_qty = int(row["quantity"])
                new_qty = current_qty + int(delta)
                if new_qty < 0:
                    raise ValueError(
                        f"Insufficient stock for '{row['name']}': available {current_qty}, requested reduction {abs(delta)}."
                    )
                conn.execute(
                    "UPDATE parts SET quantity = ?, updated_at = ? WHERE id = ?",
                    (new_qty, now, pid),
                )
                conn.execute(
                    """
                    INSERT INTO stock_movements (
                        part_id, movement_type, quantity_change, quantity_after,
                        reference, note, created_at, sync_uuid
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (pid, movement_type, int(delta), new_qty, reference, note, now, self._new_sync_uuid()),
                )
                refetched = conn.execute("SELECT * FROM parts WHERE id = ?", (pid,)).fetchone()
                updated_parts.append(self._row_to_part(refetched))
        return updated_parts

    def get_recent_movements(self, limit: int = 50) -> list[StockMovement]:
        with self._read_connect() as conn:
            rows = conn.execute(
                """
                SELECT m.*, p.name AS part_name, COALESCE(p.barcode, '') AS barcode
                FROM stock_movements m
                JOIN parts p ON p.id = m.part_id
                ORDER BY m.created_at DESC, m.id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [
            StockMovement(
                id=row["id"],
                part_id=row["part_id"],
                part_name=row["part_name"],
                barcode=row["barcode"],
                movement_type=row["movement_type"],
                quantity_change=int(row["quantity_change"]),
                quantity_after=int(row["quantity_after"]),
                reference=row["reference"] or "",
                note=row["note"] or "",
                created_at=row["created_at"],
            )
            for row in rows
        ]

    # ---- Billing & Invoices ----

    def _next_invoice_number(self, conn: sqlite3.Connection) -> str:
        today_prefix = datetime.now().strftime("SS-%Y%m%d-")
        rows = conn.execute(
            "SELECT invoice_number FROM invoices WHERE invoice_number LIKE ?",
            (f"{today_prefix}%",),
        ).fetchall()
        existing_numbers = {str(r["invoice_number"]) for r in rows}
        max_seq = 0
        for inv_no in existing_numbers:
            suffix = inv_no[len(today_prefix) :]
            seq_token = suffix.split("-", 1)[0]
            if seq_token.isdigit():
                max_seq = max(max_seq, int(seq_token))
        seq = max_seq + 1
        while f"{today_prefix}{seq:04d}" in existing_numbers:
            seq += 1
        return f"{today_prefix}{seq:04d}"

    def create_invoice(
        self,
        cart_items: list[CartItem],
        customer_name: str = "Walk-in Customer",
        customer_phone: str = "",
        vehicle_info: str = "",
        overall_discount_amount: float = 0.0,
        tax_percent: float = 0.0,
        payment_method: str = "Cash",
        notes: str = "",
    ) -> Invoice:
        if not cart_items:
            raise ValueError("Cannot create an invoice with an empty cart.")

        tax_pct = float(tax_percent)
        if not math.isfinite(tax_pct) or not (0.0 <= tax_pct <= 100.0):
            raise ValueError("Tax percentage must be between 0 and 100.")
        overall_disc = float(overall_discount_amount)
        if not math.isfinite(overall_disc) or overall_disc < 0.0:
            raise ValueError("Overall discount cannot be negative.")

        now = self._now_iso()
        with self._connect() as conn:
            # Verify stock availability (aggregating duplicate part_ids) and pricing bounds atomically
            part_costs: dict[int, float] = {}
            part_mrps: dict[int, float] = {}
            requested_by_part: dict[int, int] = {}
            stock_by_part: dict[int, tuple[str, int]] = {}
            for item in cart_items:
                qty = int(item.quantity)
                unit_price = float(item.unit_price)
                item_disc = float(item.discount_percent)
                if qty <= 0:
                    raise ValueError(f"Invalid quantity for '{item.name}'.")
                if not math.isfinite(unit_price) or unit_price < 0.0:
                    raise ValueError(f"Unit price cannot be negative for '{item.name}'.")
                if not math.isfinite(item_disc) or not (0.0 <= item_disc <= 100.0):
                    raise ValueError(f"Item discount must be between 0% and 100% for '{item.name}'.")

                if item.part_id not in stock_by_part:
                    row = conn.execute(
                        "SELECT id, name, quantity, cost_price, mrp FROM parts WHERE id = ?",
                        (item.part_id,),
                    ).fetchone()
                    if row is None:
                        raise ValueError(f"Part '{item.name}' no longer exists.")
                    stock_by_part[item.part_id] = (str(row["name"]), int(row["quantity"]))
                    part_costs[item.part_id] = max(0.0, float(row["cost_price"]))
                    part_mrps[item.part_id] = max(0.0, float(row["mrp"] or 0.0))

                part_name_db, avail = stock_by_part[item.part_id]
                raw_item_mrp = float(item.mrp or 0.0)
                if not math.isfinite(raw_item_mrp) or raw_item_mrp < 0.0:
                    raise ValueError(f"MRP cannot be negative for '{part_name_db}'.")
                item_mrp = part_mrps.get(item.part_id, 0.0) or raw_item_mrp
                net_unit_rate = unit_price * (1.0 - item_disc / 100.0)
                if item_mrp > 0.0 and net_unit_rate > item_mrp + 1e-6:
                    raise ValueError(
                        f"Selling rate for '{part_name_db}' ({net_unit_rate:.2f}) cannot exceed MRP ({item_mrp:.2f})."
                    )
                requested_by_part[item.part_id] = requested_by_part.get(item.part_id, 0) + qty
                if avail < requested_by_part[item.part_id]:
                    raise ValueError(
                        f"Insufficient stock for '{part_name_db}': available {avail}, requested {requested_by_part[item.part_id]}."
                    )

            subtotal = round(sum(item.line_total for item in cart_items), 2)
            discount = round(max(0.0, min(overall_disc, subtotal)), 2)
            taxable = max(0.0, round(subtotal - discount, 2))
            tax_amt = round(taxable * (tax_pct / 100.0), 2)
            grand_total = round(taxable + tax_amt, 2)
            invoice_no = self._next_invoice_number(conn)

            cursor = conn.execute(
                """
                INSERT INTO invoices (
                    invoice_number, customer_name, customer_phone, vehicle_info,
                    subtotal, discount_amount, tax_percent, tax_amount, grand_total,
                    payment_method, notes, created_at, sync_uuid
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    invoice_no,
                    customer_name.strip() or "Walk-in Customer",
                    customer_phone.strip(),
                    vehicle_info.strip(),
                    subtotal,
                    round(discount, 2),
                    float(tax_percent),
                    tax_amt,
                    grand_total,
                    payment_method.strip() or "Cash",
                    notes.strip(),
                    now,
                    self._new_sync_uuid(),
                ),
            )
            invoice_id = int(cursor.lastrowid)

            persisted_items: list[InvoiceItem] = []
            for item in cart_items:
                line_total = item.line_total
                unit_cost = part_costs.get(item.part_id, 0.0)
                unit_mrp = part_mrps.get(item.part_id, 0.0) or max(0.0, float(item.mrp))
                item_cursor = conn.execute(
                    """
                    INSERT INTO invoice_items (
                        invoice_id, part_id, barcode, part_number, part_name,
                        quantity, unit_price, discount_percent, line_total, cost_price, mrp
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        invoice_id,
                        item.part_id,
                        item.barcode,
                        item.part_number,
                        item.name,
                        item.quantity,
                        item.unit_price,
                        item.discount_percent,
                        line_total,
                        unit_cost,
                        unit_mrp,
                    ),
                )
                persisted_items.append(
                    InvoiceItem(
                        id=int(item_cursor.lastrowid),
                        invoice_id=invoice_id,
                        part_id=item.part_id,
                        barcode=item.barcode,
                        part_number=item.part_number,
                        part_name=item.name,
                        quantity=item.quantity,
                        unit_price=item.unit_price,
                        discount_percent=item.discount_percent,
                        line_total=line_total,
                        cost_price=unit_cost,
                        mrp=unit_mrp,
                    )
                )
                # Deduct stock and record movement
                part_row = conn.execute(
                    "SELECT quantity FROM parts WHERE id = ?", (item.part_id,)
                ).fetchone()
                new_qty = int(part_row["quantity"]) - int(item.quantity)
                if new_qty < 0:
                    raise ValueError(f"Insufficient stock for '{item.name}'.")
                conn.execute(
                    "UPDATE parts SET quantity = ?, updated_at = ? WHERE id = ?",
                    (new_qty, now, item.part_id),
                )
                conn.execute(
                    """
                    INSERT INTO stock_movements (
                        part_id, movement_type, quantity_change, quantity_after,
                        reference, note, created_at, sync_uuid
                    )
                    VALUES (?, 'SALE', ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item.part_id,
                        -int(item.quantity),
                        new_qty,
                        invoice_no,
                        f"Sold to {customer_name.strip() or 'Walk-in Customer'}",
                        now,
                        self._new_sync_uuid(),
                    ),
                )

        return Invoice(
            id=invoice_id,
            invoice_number=invoice_no,
            customer_name=customer_name.strip() or "Walk-in Customer",
            customer_phone=customer_phone.strip(),
            vehicle_info=vehicle_info.strip(),
            subtotal=subtotal,
            discount_amount=round(discount, 2),
            tax_percent=float(tax_percent),
            tax_amount=tax_amt,
            grand_total=grand_total,
            payment_method=payment_method.strip() or "Cash",
            notes=notes.strip(),
            created_at=now,
            items=persisted_items,
        )

    def list_invoices(self, limit: int = 100, search: str = "") -> list[Invoice]:
        query = "SELECT * FROM invoices WHERE 1=1"
        params: list[object] = []
        if search.strip():
            like = f"%{search.strip()}%"
            query += " AND (invoice_number LIKE ? OR customer_name LIKE ? OR customer_phone LIKE ? OR vehicle_info LIKE ?)"
            params.extend([like, like, like, like])
        query += " ORDER BY created_at DESC, id DESC LIMIT ?"
        params.append(limit)

        with self._read_connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [
            Invoice(
                id=row["id"],
                invoice_number=row["invoice_number"],
                customer_name=row["customer_name"],
                customer_phone=row["customer_phone"] or "",
                vehicle_info=row["vehicle_info"] or "",
                subtotal=float(row["subtotal"]),
                discount_amount=float(row["discount_amount"]),
                tax_percent=float(row["tax_percent"]),
                tax_amount=float(row["tax_amount"]),
                grand_total=float(row["grand_total"]),
                payment_method=row["payment_method"] or "Cash",
                notes=row["notes"] or "",
                created_at=row["created_at"],
            )
            for row in rows
        ]

    def get_invoice_with_items(self, invoice_id: int) -> Invoice | None:
        with self._read_connect() as conn:
            row = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
            if row is None:
                return None
            item_rows = conn.execute(
                "SELECT * FROM invoice_items WHERE invoice_id = ? ORDER BY id ASC",
                (invoice_id,),
            ).fetchall()
        items = [
            InvoiceItem(
                id=ir["id"],
                invoice_id=ir["invoice_id"],
                part_id=ir["part_id"],
                barcode=ir["barcode"] or "",
                part_number=ir["part_number"] or "",
                part_name=ir["part_name"],
                quantity=int(ir["quantity"]),
                unit_price=float(ir["unit_price"]),
                discount_percent=float(ir["discount_percent"]),
                line_total=float(ir["line_total"]),
                cost_price=float(ir["cost_price"] or 0.0),
                mrp=float(ir["mrp"] or 0.0) if "mrp" in ir.keys() else 0.0,
            )
            for ir in item_rows
        ]
        return Invoice(
            id=row["id"],
            invoice_number=row["invoice_number"],
            customer_name=row["customer_name"],
            customer_phone=row["customer_phone"] or "",
            vehicle_info=row["vehicle_info"] or "",
            subtotal=float(row["subtotal"]),
            discount_amount=float(row["discount_amount"]),
            tax_percent=float(row["tax_percent"]),
            tax_amount=float(row["tax_amount"]),
            grand_total=float(row["grand_total"]),
            payment_method=row["payment_method"] or "Cash",
            notes=row["notes"] or "",
            created_at=row["created_at"],
            items=items,
        )

    def clear_recent_invoices(self) -> int:
        """
        Take a safety DB backup, then delete all saved invoices & invoice line items.

        Returns the number of deleted invoices.
        """
        self.backup_database()
        now = self._now_iso()
        with self._connect() as conn:
            inv_rows = conn.execute("SELECT sync_uuid FROM invoices").fetchall()
            deleted = len(inv_rows)
            conn.execute("DELETE FROM invoice_items")
            conn.execute("DELETE FROM invoices")
            for row in inv_rows:
                self._record_tombstone(conn, "invoice", str(row["sync_uuid"] or ""), now)
            for k, v in (
                ("profit_reset_after_invoice_id", "0"),
                ("profit_reset_at", ""),
            ):
                conn.execute(
                    """
                    INSERT INTO settings (key, value) VALUES (?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (k, v),
                )
        return deleted

    # ---- Profit Password & Reset ----

    @staticmethod
    def _hash_password(password: str, salt_hex: str | None = None) -> str:
        salt = bytes.fromhex(salt_hex) if salt_hex else os.urandom(16)
        digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 120_000)
        return f"{salt.hex()}${digest.hex()}"

    def has_profit_reset_password(self) -> bool:
        return bool(self.get_setting("profit_reset_password_hash", "").strip())

    def verify_profit_reset_password(self, password: str) -> bool:
        stored = self.get_setting("profit_reset_password_hash", "").strip()
        if not stored or "$" not in stored:
            return False
        salt_hex, expected_hex = stored.split("$", 1)
        try:
            computed = self._hash_password(password, salt_hex=salt_hex).split("$", 1)[1]
        except ValueError:
            return False
        return hmac.compare_digest(computed, expected_hex)

    def set_profit_reset_password(
        self, new_password: str, current_password: str | None = None
    ) -> None:
        if len(new_password) < 4:
            raise ValueError("Password must be at least 4 characters long.")
        if self.has_profit_reset_password():
            if not current_password or not self.verify_profit_reset_password(current_password):
                raise ValueError("Current password is incorrect.")
        hashed = self._hash_password(new_password)
        self.update_settings({"profit_reset_password_hash": hashed})

    def _compute_today_profit(self, conn: sqlite3.Connection, today_prefix: str) -> tuple[float, str]:
        reset_row = conn.execute(
            "SELECT value FROM settings WHERE key = 'profit_reset_at'"
        ).fetchone()
        reset_id_row = conn.execute(
            "SELECT value FROM settings WHERE key = 'profit_reset_after_invoice_id'"
        ).fetchone()
        reset_at = str(reset_row["value"]) if reset_row else ""
        reset_after_id = int(reset_id_row["value"]) if (reset_id_row and str(reset_id_row["value"]).isdigit()) else 0

        if reset_at.startswith(today_prefix):
            net_row = conn.execute(
                """
                SELECT COALESCE(SUM(subtotal - discount_amount), 0.0) AS net_sales
                FROM invoices
                WHERE created_at LIKE ?
                  AND (created_at > ? OR (created_at = ? AND id > ?))
                """,
                (f"{today_prefix}%", reset_at, reset_at, reset_after_id),
            ).fetchone()
            cogs_row = conn.execute(
                """
                SELECT COALESCE(SUM(ii.quantity * ii.cost_price), 0.0) AS total_cogs
                FROM invoice_items ii
                JOIN invoices inv ON inv.id = ii.invoice_id
                WHERE inv.created_at LIKE ?
                  AND (inv.created_at > ? OR (inv.created_at = ? AND inv.id > ?))
                """,
                (f"{today_prefix}%", reset_at, reset_at, reset_after_id),
            ).fetchone()
            active_reset_at = reset_at
        else:
            net_row = conn.execute(
                """
                SELECT COALESCE(SUM(subtotal - discount_amount), 0.0) AS net_sales
                FROM invoices
                WHERE created_at LIKE ?
                """,
                (f"{today_prefix}%",),
            ).fetchone()
            cogs_row = conn.execute(
                """
                SELECT COALESCE(SUM(ii.quantity * ii.cost_price), 0.0) AS total_cogs
                FROM invoice_items ii
                JOIN invoices inv ON inv.id = ii.invoice_id
                WHERE inv.created_at LIKE ?
                """,
                (f"{today_prefix}%",),
            ).fetchone()
            active_reset_at = ""

        profit = round(float(net_row["net_sales"]) - float(cogs_row["total_cogs"]), 2)
        return profit, active_reset_at

    def reset_todays_profit(self, password: str, note: str = "") -> float:
        """Reset today's profit counter after verifying the admin password."""
        if not self.has_profit_reset_password():
            raise ValueError("No profit reset password is configured yet.")
        if not self.verify_profit_reset_password(password):
            raise ValueError("Incorrect password. Today's profit was not reset.")

        now = self._now_iso()
        today_prefix = now[:10]
        with self._connect() as conn:
            previous_profit, _ = self._compute_today_profit(conn, today_prefix)
            max_id_row = conn.execute("SELECT COALESCE(MAX(id), 0) AS max_id FROM invoices").fetchone()
            max_id = int(max_id_row["max_id"])
            conn.execute(
                """
                INSERT INTO profit_resets (reset_at, previous_profit, note, sync_uuid)
                VALUES (?, ?, ?, ?)
                """,
                (now, previous_profit, note.strip(), self._new_sync_uuid()),
            )
            for k, v in (
                ("profit_reset_at", now),
                ("profit_reset_after_invoice_id", str(max_id)),
            ):
                conn.execute(
                    """
                    INSERT INTO settings (key, value) VALUES (?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (k, v),
                )
        return previous_profit

    def get_profit_reset_history(self, limit: int = 20) -> list[ProfitResetRecord]:
        with self._read_connect() as conn:
            rows = conn.execute(
                "SELECT * FROM profit_resets ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            ProfitResetRecord(
                id=row["id"],
                reset_at=row["reset_at"],
                previous_profit=float(row["previous_profit"]),
                note=row["note"] or "",
            )
            for row in rows
        ]

    # ---- Update History ----

    def record_update_history(
        self,
        from_version: str,
        to_version: str,
        source_type: str,
        source_detail: str = "",
        backup_path: str = "",
    ) -> None:
        now = self._now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO update_history (
                    from_version, to_version, source_type, source_detail, backup_path, applied_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (from_version, to_version, source_type, source_detail, backup_path, now),
            )

    def get_update_history(self, limit: int = 20) -> list[dict[str, str]]:
        with self._read_connect() as conn:
            rows = conn.execute(
                "SELECT * FROM update_history ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            {
                "from_version": row["from_version"],
                "to_version": row["to_version"],
                "source_type": row["source_type"],
                "source_detail": row["source_detail"] or "",
                "backup_path": row["backup_path"] or "",
                "applied_at": row["applied_at"],
            }
            for row in rows
        ]

    # ---- Dashboard Metrics & Backups ----

    def get_dashboard_summary(self) -> dict[str, float | int | str]:
        today_prefix = datetime.now().strftime("%Y-%m-%d")
        with self._read_connect() as conn:
            parts_stats = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_skus,
                    COALESCE(SUM(quantity), 0) AS total_units,
                    COALESCE(SUM(quantity * cost_price), 0.0) AS total_cost_value,
                    COALESCE(SUM(quantity * selling_price), 0.0) AS total_retail_value,
                    COALESCE(SUM(CASE WHEN quantity <= min_stock THEN 1 ELSE 0 END), 0) AS low_stock_count
                FROM parts
                """
            ).fetchone()
            sales_stats = conn.execute(
                """
                SELECT
                    COUNT(*) AS today_invoices,
                    COALESCE(SUM(grand_total), 0.0) AS today_sales
                FROM invoices
                WHERE created_at LIKE ?
                """,
                (f"{today_prefix}%",),
            ).fetchone()
            today_profit, active_reset_at = self._compute_today_profit(conn, today_prefix)
        return {
            "total_skus": int(parts_stats["total_skus"]),
            "total_units": int(parts_stats["total_units"]),
            "total_cost_value": round(float(parts_stats["total_cost_value"]), 2),
            "total_retail_value": round(float(parts_stats["total_retail_value"]), 2),
            "low_stock_count": int(parts_stats["low_stock_count"]),
            "today_invoices": int(sales_stats["today_invoices"]),
            "today_sales": round(float(sales_stats["today_sales"]), 2),
            "today_profit": today_profit,
            "profit_reset_at": active_reset_at,
        }

    def backup_database(self, destination_dir: Path | str | None = None) -> Path:
        dest_dir = Path(destination_dir) if destination_dir else (self.db_path.parent / "backups")
        dest_dir.mkdir(parents=True, exist_ok=True)
        with self._db_lock:
            now_dt = datetime.now()
            timestamp = now_dt.strftime("%Y%m%d_%H%M%S")
            backup_path = dest_dir / f"ss_auto_parts_backup_{timestamp}.db"
            if backup_path.exists():
                backup_path = dest_dir / f"ss_auto_parts_backup_{timestamp}_{now_dt.strftime('%f')}.db"
            seq = 2
            while backup_path.exists():
                backup_path = dest_dir / f"ss_auto_parts_backup_{timestamp}_{now_dt.strftime('%f')}_{seq}.db"
                seq += 1
            src_conn = sqlite3.connect(self.db_path, timeout=15.0)
            dst_conn = sqlite3.connect(backup_path, timeout=15.0)
            try:
                src_conn.execute("PRAGMA busy_timeout = 15000")
                src_conn.backup(dst_conn)
                dst_conn.commit()
            finally:
                dst_conn.close()
                src_conn.close()
        return backup_path

    def restore_database(self, source_path: Path | str) -> None:
        src = Path(source_path)
        if not src.exists() or not src.is_file():
            raise FileNotFoundError(f"Backup file not found: {src}")
        # Validate backup integrity and required schema BEFORE overwriting live DB
        check_conn: sqlite3.Connection | None = None
        try:
            check_conn = sqlite3.connect(f"file:{src.resolve()}?mode=ro", uri=True, timeout=5.0)
            chk = check_conn.execute("PRAGMA quick_check").fetchone()
            if not chk or str(chk[0]).lower() != "ok":
                raise ValueError("Selected backup file failed SQLite integrity verification.")
            tbl = check_conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'parts'"
            ).fetchone()
            if tbl is None:
                raise ValueError("Selected file is not a valid SS Auto Spare Parts database backup.")
        except sqlite3.DatabaseError as exc:
            raise ValueError(f"Selected file is not a valid SQLite database: {exc}") from exc
        finally:
            if check_conn is not None:
                check_conn.close()

        with self._db_lock:
            self.backup_database()
            for wal_suffix in ("-wal", "-shm"):
                Path(f"{self.db_path}{wal_suffix}").unlink(missing_ok=True)
            shutil.copy2(src, self.db_path)
            self._init_schema()
            self._seed_default_settings()
            self.update_settings({"sync_last_etag": "", "sync_last_digest": ""})
            self._write_epoch += 1
            self._settings_cache = None

    # ---- Multi-PC Cloud Sync Snapshot & Smart Merge ----

    def export_sync_snapshot(self) -> dict[str, Any]:
        """Export complete store catalog, stock movements, invoices, profit resets, and tombstones."""
        with self._read_connect() as conn:
            conn.execute("BEGIN")
            s_rows = conn.execute("SELECT key, value FROM settings").fetchall()
            settings = dict(DEFAULT_SETTINGS)
            for sr in s_rows:
                k = str(sr["key"])
                v = str(sr["value"])
                settings[k] = _unprotect_secret(v) if k in _SECRET_SETTINGS_KEYS else v

            part_rows = conn.execute("SELECT * FROM parts ORDER BY id ASC").fetchall()
            part_id_to_uuid = {int(r["id"]): str(r["sync_uuid"]) for r in part_rows}

            parts_data = [
                {
                    "sync_uuid": str(r["sync_uuid"]),
                    "barcode": r["barcode"] or "",
                    "part_number": r["part_number"] or "",
                    "name": r["name"],
                    "category": r["category"] or "General",
                    "brand": r["brand"] or "",
                    "vehicle_compatibility": r["vehicle_compatibility"] or "",
                    "rack_location": r["rack_location"] or "",
                    "cost_price": float(r["cost_price"]),
                    "mrp": float(r["mrp"] or 0.0) if "mrp" in r.keys() else 0.0,
                    "selling_price": float(r["selling_price"]),
                    "quantity": int(r["quantity"]),
                    "min_stock": int(r["min_stock"]),
                    "notes": r["notes"] or "",
                    "created_at": r["created_at"],
                    "updated_at": r["updated_at"],
                }
                for r in part_rows
            ]

            mv_rows = conn.execute(
                "SELECT * FROM stock_movements ORDER BY created_at ASC, id ASC"
            ).fetchall()
            movements_data = [
                {
                    "sync_uuid": str(r["sync_uuid"]),
                    "part_sync_uuid": part_id_to_uuid.get(int(r["part_id"]), ""),
                    "movement_type": r["movement_type"],
                    "quantity_change": int(r["quantity_change"]),
                    "quantity_after": int(r["quantity_after"]),
                    "reference": r["reference"] or "",
                    "note": r["note"] or "",
                    "created_at": r["created_at"],
                }
                for r in mv_rows
                if int(r["part_id"]) in part_id_to_uuid
            ]

            inv_rows = conn.execute(
                "SELECT * FROM invoices ORDER BY created_at ASC, id ASC"
            ).fetchall()
            item_rows = conn.execute(
                "SELECT * FROM invoice_items ORDER BY invoice_id ASC, id ASC"
            ).fetchall()
            items_by_inv: dict[int, list[dict[str, Any]]] = {}
            for ir in item_rows:
                pid = ir["part_id"]
                items_by_inv.setdefault(int(ir["invoice_id"]), []).append(
                    {
                        "part_sync_uuid": part_id_to_uuid.get(int(pid), "") if pid is not None else "",
                        "barcode": ir["barcode"] or "",
                        "part_number": ir["part_number"] or "",
                        "part_name": ir["part_name"],
                        "quantity": int(ir["quantity"]),
                        "unit_price": float(ir["unit_price"]),
                        "discount_percent": float(ir["discount_percent"]),
                        "line_total": float(ir["line_total"]),
                        "cost_price": float(ir["cost_price"]),
                        "mrp": float(ir["mrp"] or 0.0) if "mrp" in ir.keys() else 0.0,
                    }
                )

            inv_id_to_uuid: dict[int, str] = {}
            invoices_data: list[dict[str, Any]] = []
            for r in inv_rows:
                iid = int(r["id"])
                suuid = str(r["sync_uuid"])
                inv_id_to_uuid[iid] = suuid
                invoices_data.append(
                    {
                        "sync_uuid": suuid,
                        "invoice_number": r["invoice_number"],
                        "customer_name": r["customer_name"] or "Walk-in Customer",
                        "customer_phone": r["customer_phone"] or "",
                        "vehicle_info": r["vehicle_info"] or "",
                        "subtotal": float(r["subtotal"]),
                        "discount_amount": float(r["discount_amount"]),
                        "tax_percent": float(r["tax_percent"]),
                        "tax_amount": float(r["tax_amount"]),
                        "grand_total": float(r["grand_total"]),
                        "payment_method": r["payment_method"] or "Cash",
                        "notes": r["notes"] or "",
                        "created_at": r["created_at"],
                        "items": items_by_inv.get(iid, []),
                    }
                )

            reset_rows = conn.execute(
                "SELECT * FROM profit_resets ORDER BY reset_at ASC, id ASC"
            ).fetchall()
            resets_data = [
                {
                    "sync_uuid": str(r["sync_uuid"]),
                    "reset_at": r["reset_at"],
                    "previous_profit": float(r["previous_profit"]),
                    "note": r["note"] or "",
                }
                for r in reset_rows
            ]

            tomb_rows = conn.execute(
                "SELECT entity_type, sync_uuid, deleted_at FROM sync_tombstones"
            ).fetchall()
            tombstones_data = [
                {
                    "entity_type": r["entity_type"],
                    "sync_uuid": r["sync_uuid"],
                    "deleted_at": r["deleted_at"],
                }
                for r in tomb_rows
            ]

        after_inv_raw = settings.get("profit_reset_after_invoice_id", "0")
        after_inv_id = int(after_inv_raw) if str(after_inv_raw).isdigit() else 0
        return {
            "schema_version": 1,
            "app_version": APP_VERSION,
            "exported_at": self._now_iso(),
            "source_device_id": settings.get("sync_device_id", ""),
            "source_device_name": settings.get("sync_device_name", ""),
            "parts": parts_data,
            "stock_movements": movements_data,
            "invoices": invoices_data,
            "profit_resets": resets_data,
            "profit_reset_state": {
                "profit_reset_at": settings.get("profit_reset_at", ""),
                "profit_reset_after_invoice_uuid": inv_id_to_uuid.get(after_inv_id, ""),
            },
            "tombstones": tombstones_data,
            "store_settings": {k: settings.get(k, "") for k in SYNCABLE_STORE_SETTINGS_KEYS},
            "store_settings_updated_at": settings.get("store_settings_updated_at", ""),
            "synced_settings": {k: settings.get(k, "") for k in SYNCABLE_SETTINGS_KEYS},
            "synced_settings_timestamps": {
                k: settings.get(f"sync_setting_ts_{k}", "")
                for k in SYNCABLE_SETTINGS_KEYS
                if settings.get(f"sync_setting_ts_{k}", "")
            },
        }

    def _snapshot_has_overwrites_or_deletes(self, snapshot: dict[str, Any]) -> bool:
        """Return True when incoming snapshot would overwrite or delete local records."""
        remote_parts = snapshot.get("parts") or []
        remote_tombs = snapshot.get("tombstones") or []
        with self._read_connect() as conn:
            local_parts = {
                str(r["sync_uuid"]): str(r["updated_at"])
                for r in conn.execute("SELECT sync_uuid, updated_at FROM parts").fetchall()
            }
            local_invs = {
                str(r["sync_uuid"]): str(r["created_at"])
                for r in conn.execute("SELECT sync_uuid, created_at FROM invoices").fetchall()
            }
        for rp in remote_parts:
            suuid = str(rp.get("sync_uuid") or "")
            if suuid in local_parts and str(rp.get("updated_at") or "") > local_parts[suuid]:
                return True
        for rt in remote_tombs:
            etype = str(rt.get("entity_type") or "")
            suuid = str(rt.get("sync_uuid") or "")
            del_at = str(rt.get("deleted_at") or "")
            if etype == "part" and suuid in local_parts and del_at >= local_parts[suuid]:
                return True
            if etype == "invoice" and suuid in local_invs and del_at >= local_invs[suuid]:
                return True
        return False

    def merge_sync_snapshot(
        self,
        snapshot: dict[str, Any],
        create_backup: bool = True,
    ) -> dict[str, int | bool]:
        """Merge a remote sync snapshot into this SQLite database atomically."""
        if not isinstance(snapshot, dict) or not isinstance(snapshot.get("parts"), list):
            raise ValueError("Invalid sync snapshot format.")

        if create_backup and self._snapshot_has_overwrites_or_deletes(snapshot):
            self.backup_database()

        with self._connect() as conn:
            tombstones = self._merge_tombstones(conn, snapshot.get("tombstones") or [])
            part_stats, uuid_remap, part_uuid_to_id = self._merge_parts(
                conn, snapshot.get("parts") or [], tombstones
            )
            inv_stats = self._merge_invoices(
                conn,
                snapshot.get("invoices") or [],
                tombstones,
                uuid_remap,
                part_uuid_to_id,
                str(snapshot.get("source_device_id") or ""),
            )
            movements_added = self._merge_stock_movements(
                conn,
                snapshot.get("stock_movements") or [],
                uuid_remap,
                part_uuid_to_id,
            )
            resets_added, settings_updated, profit_state_updated = (
                self._merge_profit_resets_and_settings(conn, snapshot)
            )

        changed = any(
            v > 0
            for v in (
                part_stats["parts_added"],
                part_stats["parts_updated"],
                part_stats["parts_deleted"],
                inv_stats["invoices_added"],
                inv_stats["invoices_deleted"],
                movements_added,
                resets_added,
                settings_updated,
            )
        ) or profit_state_updated
        return {
            **part_stats,
            **inv_stats,
            "movements_added": movements_added,
            "resets_added": resets_added,
            "settings_updated": settings_updated,
            "profit_state_updated": profit_state_updated,
            "changed": changed,
        }

    def _merge_tombstones(
        self,
        conn: sqlite3.Connection,
        remote_tombstones: list[dict[str, Any]],
    ) -> dict[tuple[str, str], str]:
        for rt in remote_tombstones:
            etype = str(rt.get("entity_type") or "").strip()
            suuid = str(rt.get("sync_uuid") or "").strip()
            del_at = str(rt.get("deleted_at") or "").strip()
            if etype and suuid and del_at:
                self._record_tombstone(conn, etype, suuid, del_at)
        rows = conn.execute(
            "SELECT entity_type, sync_uuid, deleted_at FROM sync_tombstones"
        ).fetchall()
        return {
            (str(r["entity_type"]), str(r["sync_uuid"])): str(r["deleted_at"])
            for r in rows
        }

    def _merge_parts(
        self,
        conn: sqlite3.Connection,
        remote_parts: list[dict[str, Any]],
        tombstones: dict[tuple[str, str], str],
    ) -> tuple[dict[str, int], dict[str, str], dict[str, int]]:
        local_rows = conn.execute("SELECT * FROM parts").fetchall()
        by_uuid: dict[str, sqlite3.Row] = {str(r["sync_uuid"]): r for r in local_rows}
        by_barcode: dict[str, sqlite3.Row] = {
            str(r["barcode"]).strip(): r for r in local_rows if (r["barcode"] or "").strip()
        }

        uuid_remap: dict[str, str] = {}
        added = updated = deleted = 0

        def _part_tie_tuple(
            name: str,
            sell: float,
            cost: float,
            mrp: float,
            qty: int,
            min_stock: int,
            bc: str | None,
            part_no: str,
            cat: str,
            brand: str,
            veh: str,
            rack: str,
            notes: str,
        ) -> tuple:
            return (
                name,
                round(float(sell), 2),
                round(float(cost), 2),
                round(float(mrp), 2),
                int(qty),
                int(min_stock),
                bc or "",
                part_no,
                cat,
                brand,
                veh,
                rack,
                notes,
            )

        def _extract_remote_fields(rp: dict[str, Any]) -> tuple:
            r_cost = float(rp.get("cost_price") or 0.0)
            r_sell = float(rp.get("selling_price") or 0.0)
            if "mrp" in rp:
                r_mrp = float(rp.get("mrp") or 0.0)
            else:
                if r_cost > r_sell:
                    r_mrp = r_cost
                    r_cost = 0.0
                else:
                    r_mrp = 0.0
            r_bc = (str(rp.get("barcode") or "").strip()) or None
            return (
                r_bc,
                str(rp.get("part_number") or "").strip(),
                str(rp.get("name") or "").strip(),
                str(rp.get("category") or "General").strip() or "General",
                str(rp.get("brand") or "").strip(),
                str(rp.get("vehicle_compatibility") or "").strip(),
                str(rp.get("rack_location") or "").strip(),
                r_cost,
                r_mrp,
                r_sell,
                int(rp.get("quantity") or 0),
                int(rp.get("min_stock") or 2),
                str(rp.get("notes") or "").strip(),
            )

        def _apply_update(
            local_match: sqlite3.Row,
            target_uuid: str,
            r_updated: str,
            fields: tuple,
            matched_by_barcode: bool,
        ) -> bool:
            (
                r_bc,
                r_part_no,
                r_name,
                r_cat,
                r_brand,
                r_veh,
                r_rack,
                r_cost,
                r_mrp,
                r_sell,
                r_qty,
                r_min_stock,
                r_notes,
            ) = fields
            l_uuid = str(local_match["sync_uuid"])
            old_bc = (local_match["barcode"] or "").strip()
            safe_bc = r_bc
            if safe_bc and safe_bc in by_barcode and int(by_barcode[safe_bc]["id"]) != int(local_match["id"]):
                other = by_barcode[safe_bc]
                other_updated = str(other["updated_at"] or "")
                # If remote record is strictly newer (or wins same-second tie-break), free barcode from older local holder;
                # otherwise keep existing holder's barcode rather than wiping incoming winner arbitrarily.
                if r_updated > other_updated:
                    conn.execute("UPDATE parts SET barcode = NULL WHERE id = ?", (int(other["id"]),))
                    by_barcode.pop(safe_bc, None)
                    ref_other = conn.execute("SELECT * FROM parts WHERE id = ?", (other["id"],)).fetchone()
                    if ref_other:
                        by_uuid[str(ref_other["sync_uuid"])] = ref_other
                else:
                    safe_bc = None
            if matched_by_barcode and l_uuid != target_uuid:
                by_uuid.pop(l_uuid, None)
                uuid_remap[l_uuid] = target_uuid
            conn.execute(
                """
                UPDATE parts
                SET barcode = ?, part_number = ?, name = ?, category = ?, brand = ?,
                    vehicle_compatibility = ?, rack_location = ?, cost_price = ?, mrp = ?,
                    selling_price = ?, quantity = ?, min_stock = ?, notes = ?,
                    updated_at = ?, sync_uuid = ?
                WHERE id = ?
                """,
                (
                    safe_bc,
                    r_part_no,
                    r_name,
                    r_cat,
                    r_brand,
                    r_veh,
                    r_rack,
                    r_cost,
                    r_mrp,
                    r_sell,
                    r_qty,
                    r_min_stock,
                    r_notes,
                    r_updated,
                    target_uuid,
                    int(local_match["id"]),
                ),
            )
            refetched = conn.execute("SELECT * FROM parts WHERE id = ?", (local_match["id"],)).fetchone()
            if refetched:
                by_uuid[target_uuid] = refetched
                if old_bc and by_barcode.get(old_bc) is not None and int(by_barcode[old_bc]["id"]) == int(local_match["id"]):
                    by_barcode.pop(old_bc, None)
                if safe_bc:
                    by_barcode[safe_bc] = refetched
            return True

        # Pass 1: apply remote tombstones & update all parts matching by sync_uuid first
        # (releases swapped/changed barcodes cleanly before Pass 2 barcode fallback matching).
        unmatched_remote: list[dict[str, Any]] = []
        for rp in remote_parts:
            r_uuid = str(rp.get("sync_uuid") or "").strip()
            r_name = str(rp.get("name") or "").strip()
            r_updated = str(rp.get("updated_at") or "")
            if not r_uuid or not r_name:
                continue

            del_at = tombstones.get(("part", r_uuid), "")
            if del_at and del_at >= r_updated:
                existing = by_uuid.get(r_uuid)
                if existing and del_at >= str(existing["updated_at"] or ""):
                    conn.execute("DELETE FROM parts WHERE id = ?", (existing["id"],))
                    by_uuid.pop(r_uuid, None)
                    old_bc = (existing["barcode"] or "").strip()
                    if old_bc and by_barcode.get(old_bc) is not None and int(by_barcode[old_bc]["id"]) == int(existing["id"]):
                        by_barcode.pop(old_bc, None)
                    deleted += 1
                continue

            local_match = by_uuid.get(r_uuid)
            if local_match is None:
                unmatched_remote.append(rp)
                continue

            fields = _extract_remote_fields(rp)
            r_bc, r_part_no, _, r_cat, r_brand, r_veh, r_rack, r_cost, r_mrp, r_sell, r_qty, r_min_stock, r_notes = fields
            l_updated = str(local_match["updated_at"] or "")
            should_apply = r_updated > l_updated
            if not should_apply and r_updated == l_updated:
                r_tup = _part_tie_tuple(
                    r_name, r_sell, r_cost, r_mrp, r_qty, r_min_stock, r_bc, r_part_no, r_cat, r_brand, r_veh, r_rack, r_notes
                )
                l_tup = _part_tie_tuple(
                    str(local_match["name"] or ""),
                    float(local_match["selling_price"] or 0.0),
                    float(local_match["cost_price"] or 0.0),
                    float(local_match["mrp"] or 0.0) if "mrp" in local_match.keys() else 0.0,
                    int(local_match["quantity"] or 0),
                    int(local_match["min_stock"] or 2),
                    (local_match["barcode"] or "").strip() or None,
                    str(local_match["part_number"] or ""),
                    str(local_match["category"] or "General"),
                    str(local_match["brand"] or ""),
                    str(local_match["vehicle_compatibility"] or ""),
                    str(local_match["rack_location"] or ""),
                    str(local_match["notes"] or ""),
                )
                should_apply = r_tup > l_tup
            if should_apply:
                _apply_update(local_match, r_uuid, r_updated, fields, matched_by_barcode=False)
                updated += 1

        # Pass 2: match remaining remote parts by barcode fallback or insert new parts
        for rp in unmatched_remote:
            r_uuid = str(rp.get("sync_uuid") or "").strip()
            r_updated = str(rp.get("updated_at") or "")
            fields = _extract_remote_fields(rp)
            r_bc, r_part_no, r_name, r_cat, r_brand, r_veh, r_rack, r_cost, r_mrp, r_sell, r_qty, r_min_stock, r_notes = fields

            local_match = by_barcode[r_bc] if (r_bc and r_bc in by_barcode) else None
            if local_match is None:
                conn.execute(
                    """
                    INSERT INTO parts (
                        barcode, part_number, name, category, brand,
                        vehicle_compatibility, rack_location, cost_price, mrp,
                        selling_price, quantity, min_stock, notes,
                        created_at, updated_at, sync_uuid, is_new
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                    """,
                    (
                        r_bc,
                        r_part_no,
                        r_name,
                        r_cat,
                        r_brand,
                        r_veh,
                        r_rack,
                        r_cost,
                        r_mrp,
                        r_sell,
                        r_qty,
                        r_min_stock,
                        r_notes,
                        str(rp.get("created_at") or r_updated or self._now_iso()),
                        r_updated or self._now_iso(),
                        r_uuid,
                    ),
                )
                row = conn.execute("SELECT * FROM parts WHERE sync_uuid = ?", (r_uuid,)).fetchone()
                if row:
                    by_uuid[r_uuid] = row
                    if r_bc:
                        by_barcode[r_bc] = row
                added += 1
                continue

            l_uuid = str(local_match["sync_uuid"])
            l_updated = str(local_match["updated_at"] or "")
            should_apply = r_updated > l_updated
            if not should_apply and r_updated == l_updated:
                r_tup = _part_tie_tuple(
                    r_name, r_sell, r_cost, r_mrp, r_qty, r_min_stock, r_bc, r_part_no, r_cat, r_brand, r_veh, r_rack, r_notes
                )
                l_tup = _part_tie_tuple(
                    str(local_match["name"] or ""),
                    float(local_match["selling_price"] or 0.0),
                    float(local_match["cost_price"] or 0.0),
                    float(local_match["mrp"] or 0.0) if "mrp" in local_match.keys() else 0.0,
                    int(local_match["quantity"] or 0),
                    int(local_match["min_stock"] or 2),
                    (local_match["barcode"] or "").strip() or None,
                    str(local_match["part_number"] or ""),
                    str(local_match["category"] or "General"),
                    str(local_match["brand"] or ""),
                    str(local_match["vehicle_compatibility"] or ""),
                    str(local_match["rack_location"] or ""),
                    str(local_match["notes"] or ""),
                )
                should_apply = r_tup > l_tup

            if should_apply:
                _apply_update(local_match, r_uuid, r_updated, fields, matched_by_barcode=True)
                updated += 1
            elif r_uuid != l_uuid:
                uuid_remap[r_uuid] = l_uuid

        # Enforce any remote tombstones against remaining local parts
        for (etype, suuid), del_at in list(tombstones.items()):
            if etype != "part":
                continue
            local_part = by_uuid.get(suuid)
            if local_part is None:
                continue
            if del_at >= str(local_part["updated_at"] or ""):
                conn.execute("DELETE FROM parts WHERE id = ?", (local_part["id"],))
                by_uuid.pop(suuid, None)
                old_bc = (local_part["barcode"] or "").strip()
                if old_bc and by_barcode.get(old_bc) is not None and int(by_barcode[old_bc]["id"]) == int(local_part["id"]):
                    by_barcode.pop(old_bc, None)
                deleted += 1
            else:
                # Re-edited strictly more recently than deletion; clear stale tombstone
                conn.execute(
                    "DELETE FROM sync_tombstones WHERE entity_type = 'part' AND sync_uuid = ?",
                    (suuid,),
                )

        part_uuid_to_id = {
            str(r["sync_uuid"]): int(r["id"])
            for r in conn.execute("SELECT id, sync_uuid FROM parts").fetchall()
        }
        return (
            {"parts_added": added, "parts_updated": updated, "parts_deleted": deleted},
            uuid_remap,
            part_uuid_to_id,
        )

    def _merge_invoices(
        self,
        conn: sqlite3.Connection,
        remote_invoices: list[dict[str, Any]],
        tombstones: dict[tuple[str, str], str],
        uuid_remap: dict[str, str],
        part_uuid_to_id: dict[str, int],
        source_device_id: str,
    ) -> dict[str, int]:
        local_rows = conn.execute("SELECT id, invoice_number, created_at, sync_uuid FROM invoices").fetchall()
        by_uuid = {str(r["sync_uuid"]): r for r in local_rows}
        existing_numbers = {str(r["invoice_number"]) for r in local_rows}

        added = deleted = 0
        for (etype, suuid), del_at in tombstones.items():
            if etype == "invoice" and suuid in by_uuid and del_at >= str(by_uuid[suuid]["created_at"] or ""):
                conn.execute("DELETE FROM invoices WHERE id = ?", (by_uuid[suuid]["id"],))
                by_uuid.pop(suuid, None)
                deleted += 1

        suffix_tag = (source_device_id or "SYNC")[:4].upper()
        for ri in remote_invoices:
            r_uuid = str(ri.get("sync_uuid") or "").strip()
            r_created = str(ri.get("created_at") or "")
            if not r_uuid or r_uuid in by_uuid:
                continue
            del_at = tombstones.get(("invoice", r_uuid), "")
            if del_at and del_at >= r_created:
                continue

            base_no = str(ri.get("invoice_number") or f"SYNC-{r_uuid[:8]}").strip()
            inv_no = base_no
            seq = 1
            while inv_no in existing_numbers:
                inv_no = f"{base_no}-{suffix_tag}" if seq == 1 else f"{base_no}-{suffix_tag}{seq}"
                seq += 1
            existing_numbers.add(inv_no)

            cursor = conn.execute(
                """
                INSERT INTO invoices (
                    invoice_number, customer_name, customer_phone, vehicle_info,
                    subtotal, discount_amount, tax_percent, tax_amount, grand_total,
                    payment_method, notes, created_at, sync_uuid
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    inv_no,
                    str(ri.get("customer_name") or "Walk-in Customer"),
                    str(ri.get("customer_phone") or ""),
                    str(ri.get("vehicle_info") or ""),
                    float(ri.get("subtotal") or 0.0),
                    float(ri.get("discount_amount") or 0.0),
                    float(ri.get("tax_percent") or 0.0),
                    float(ri.get("tax_amount") or 0.0),
                    float(ri.get("grand_total") or 0.0),
                    str(ri.get("payment_method") or "Cash"),
                    str(ri.get("notes") or ""),
                    r_created or self._now_iso(),
                    r_uuid,
                ),
            )
            inv_id = int(cursor.lastrowid)
            for item in ri.get("items") or []:
                raw_puuid = str(item.get("part_sync_uuid") or "")
                mapped_puuid = uuid_remap.get(raw_puuid, raw_puuid)
                pid = part_uuid_to_id.get(mapped_puuid)
                i_unit = float(item.get("unit_price") or 0.0)
                i_cost = float(item.get("cost_price") or 0.0)
                if "mrp" in item:
                    i_mrp = float(item.get("mrp") or 0.0)
                else:
                    if i_cost > i_unit:
                        i_mrp = i_cost
                        i_cost = 0.0
                    else:
                        i_mrp = 0.0
                conn.execute(
                    """
                    INSERT INTO invoice_items (
                        invoice_id, part_id, barcode, part_number, part_name,
                        quantity, unit_price, discount_percent, line_total, cost_price, mrp
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        inv_id,
                        pid,
                        str(item.get("barcode") or ""),
                        str(item.get("part_number") or ""),
                        str(item.get("part_name") or ""),
                        int(item.get("quantity") or 0),
                        i_unit,
                        float(item.get("discount_percent") or 0.0),
                        float(item.get("line_total") or 0.0),
                        i_cost,
                        i_mrp,
                    ),
                )
            added += 1

        return {"invoices_added": added, "invoices_deleted": deleted}

    def _merge_stock_movements(
        self,
        conn: sqlite3.Connection,
        remote_movements: list[dict[str, Any]],
        uuid_remap: dict[str, str],
        part_uuid_to_id: dict[str, int],
    ) -> int:
        existing_uuids = {
            str(r["sync_uuid"])
            for r in conn.execute("SELECT sync_uuid FROM stock_movements").fetchall()
        }
        added = 0
        for rm in remote_movements:
            r_uuid = str(rm.get("sync_uuid") or "").strip()
            if not r_uuid or r_uuid in existing_uuids:
                continue
            raw_puuid = str(rm.get("part_sync_uuid") or "").strip()
            mapped_puuid = uuid_remap.get(raw_puuid, raw_puuid)
            part_id = part_uuid_to_id.get(mapped_puuid)
            if part_id is None:
                continue
            conn.execute(
                """
                INSERT INTO stock_movements (
                    part_id, movement_type, quantity_change, quantity_after,
                    reference, note, created_at, sync_uuid
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    part_id,
                    str(rm.get("movement_type") or "ADJUST"),
                    int(rm.get("quantity_change") or 0),
                    int(rm.get("quantity_after") or 0),
                    str(rm.get("reference") or ""),
                    str(rm.get("note") or ""),
                    str(rm.get("created_at") or self._now_iso()),
                    r_uuid,
                ),
            )
            existing_uuids.add(r_uuid)
            added += 1
        return added

    def _merge_profit_resets_and_settings(
        self,
        conn: sqlite3.Connection,
        snapshot: dict[str, Any],
    ) -> tuple[int, int, bool]:
        existing_resets = {
            str(r["sync_uuid"])
            for r in conn.execute("SELECT sync_uuid FROM profit_resets").fetchall()
        }
        added = 0
        for rr in snapshot.get("profit_resets") or []:
            r_uuid = str(rr.get("sync_uuid") or "").strip()
            if not r_uuid or r_uuid in existing_resets:
                continue
            conn.execute(
                """
                INSERT INTO profit_resets (reset_at, previous_profit, note, sync_uuid)
                VALUES (?, ?, ?, ?)
                """,
                (
                    str(rr.get("reset_at") or ""),
                    float(rr.get("previous_profit") or 0.0),
                    str(rr.get("note") or ""),
                    r_uuid,
                ),
            )
            existing_resets.add(r_uuid)
            added += 1

        # Reconcile profit reset state cleanly if remote reset is newer
        profit_state_updated = False
        reset_state = snapshot.get("profit_reset_state") or {}
        r_reset_at = str(reset_state.get("profit_reset_at") or "").strip()
        local_reset_row = conn.execute(
            "SELECT value FROM settings WHERE key = 'profit_reset_at'"
        ).fetchone()
        local_reset_at = str(local_reset_row["value"]).strip() if local_reset_row else ""
        if r_reset_at and r_reset_at > local_reset_at:
            after_uuid = str(reset_state.get("profit_reset_after_invoice_uuid") or "").strip()
            inv_row = (
                conn.execute("SELECT id FROM invoices WHERE sync_uuid = ?", (after_uuid,)).fetchone()
                if after_uuid
                else None
            )
            if inv_row is not None:
                after_id = int(inv_row["id"])
            else:
                after_id = 0
            for k, v in (
                ("profit_reset_at", r_reset_at),
                ("profit_reset_after_invoice_id", str(after_id)),
            ):
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (k, v),
                )
            profit_state_updated = True

        # Merge all syncable settings with per-key timestamps (plus legacy store_settings fallback)
        local_settings = dict(DEFAULT_SETTINGS)
        for row in conn.execute("SELECT key, value FROM settings").fetchall():
            local_settings[str(row["key"])] = str(row["value"])

        remote_settings: dict[str, str] = {}
        remote_ts_map: dict[str, str] = {}

        remote_store_ts = str(snapshot.get("store_settings_updated_at") or "").strip()
        remote_store_settings = snapshot.get("store_settings") or {}
        if isinstance(remote_store_settings, dict):
            for key in SYNCABLE_STORE_SETTINGS_KEYS:
                if key in remote_store_settings:
                    remote_settings[key] = str(remote_store_settings[key])
                    if remote_store_ts:
                        remote_ts_map[key] = remote_store_ts

        remote_synced_settings = snapshot.get("synced_settings") or {}
        remote_synced_ts = snapshot.get("synced_settings_timestamps") or {}
        if isinstance(remote_synced_settings, dict):
            for key in SYNCABLE_SETTINGS_KEYS:
                if key in remote_synced_settings:
                    remote_settings[key] = str(remote_synced_settings[key])
                    if isinstance(remote_synced_ts, dict):
                        ts_val = str(remote_synced_ts.get(key) or "").strip()
                        if ts_val:
                            remote_ts_map[key] = ts_val

        settings_updated = 0
        latest_store_ts = local_settings.get("store_settings_updated_at", "").strip()
        for key in SYNCABLE_SETTINGS_KEYS:
            if key not in remote_settings:
                continue
            r_val = remote_settings[key]
            r_ts = remote_ts_map.get(key, "")
            l_val = local_settings.get(key, DEFAULT_SETTINGS.get(key, ""))
            l_ts = local_settings.get(f"sync_setting_ts_{key}", "").strip()

            should_apply = False
            if r_ts and (r_ts > l_ts or (r_ts == l_ts and r_val > l_val)):
                should_apply = True
            elif not r_ts and not l_ts and l_val == DEFAULT_SETTINGS.get(key, "") and r_val != l_val:
                should_apply = True

            if should_apply:
                if r_val != l_val:
                    conn.execute(
                        "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                        (key, r_val),
                    )
                    settings_updated += 1
                if r_ts:
                    conn.execute(
                        "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                        (f"sync_setting_ts_{key}", r_ts),
                    )
                    if key in SYNCABLE_STORE_SETTINGS_KEYS and r_ts > latest_store_ts:
                        latest_store_ts = r_ts

        if latest_store_ts > local_settings.get("store_settings_updated_at", "").strip():
            conn.execute(
                "INSERT INTO settings (key, value) VALUES ('store_settings_updated_at', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (latest_store_ts,),
            )

        return added, settings_updated, profit_state_updated
