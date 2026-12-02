"""SQLite persistence layer for SS AUTO SPARE PARTS."""

from contextlib import contextmanager
from datetime import datetime
import hashlib
import hmac
import os
from pathlib import Path
import shutil
import sqlite3
from typing import Iterator

from app.config import BACKUP_DIR, DB_PATH, DEFAULT_SETTINGS
from app.models import (
    CartItem,
    Invoice,
    InvoiceItem,
    Part,
    ProfitResetRecord,
    StockMovement,
)


class DatabaseManager:
    """Handles all SQLite database operations with transactional safety."""

    def __init__(self, db_path: Path | str = DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()
        self._seed_default_settings()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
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
                    selling_price REAL NOT NULL DEFAULT 0.0,
                    quantity INTEGER NOT NULL DEFAULT 0,
                    min_stock INTEGER NOT NULL DEFAULT 2,
                    notes TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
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

    def _seed_default_settings(self) -> None:
        with self._connect() as conn:
            for key, value in DEFAULT_SETTINGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                    (key, value),
                )
            default_manifest = DEFAULT_SETTINGS.get("update_manifest_url", "")
            if default_manifest:
                conn.execute(
                    "UPDATE settings SET value = ? WHERE key = 'update_manifest_url' AND TRIM(value) = ''",
                    (default_manifest,),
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
            selling_price=float(row["selling_price"]),
            quantity=int(row["quantity"]),
            min_stock=int(row["min_stock"]),
            notes=row["notes"] or "",
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    # ---- Settings ----

    def get_settings(self) -> dict[str, str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        merged = dict(DEFAULT_SETTINGS)
        for row in rows:
            merged[row["key"]] = row["value"]
        return merged

    def get_setting(self, key: str, default: str = "") -> str:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        if row is not None:
            return str(row["value"])
        return DEFAULT_SETTINGS.get(key, default)

    def update_settings(self, updates: dict[str, str]) -> None:
        with self._connect() as conn:
            for key, value in updates.items():
                conn.execute(
                    """
                    INSERT INTO settings (key, value) VALUES (?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (key, str(value)),
                )

    # ---- Parts CRUD ----

    @staticmethod
    def _normalize_barcode(barcode: str) -> str | None:
        cleaned = (barcode or "").strip()
        return cleaned if cleaned else None

    def add_part(self, part: Part) -> int:
        now = self._now_iso()
        barcode_val = self._normalize_barcode(part.barcode)
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO parts (
                    barcode, part_number, name, category, brand,
                    vehicle_compatibility, rack_location, cost_price,
                    selling_price, quantity, min_stock, notes, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    float(part.selling_price),
                    int(part.quantity),
                    int(part.min_stock),
                    part.notes.strip(),
                    now,
                    now,
                ),
            )
            part_id = int(cursor.lastrowid)
            if part.quantity != 0:
                conn.execute(
                    """
                    INSERT INTO stock_movements (
                        part_id, movement_type, quantity_change, quantity_after,
                        reference, note, created_at
                    )
                    VALUES (?, 'IN', ?, ?, 'INITIAL', 'Initial stock entry', ?)
                    """,
                    (part_id, int(part.quantity), int(part.quantity), now),
                )
        return part_id

    def update_part(self, part: Part) -> None:
        if part.id is None:
            raise ValueError("Part ID is required for update.")
        now = self._now_iso()
        barcode_val = self._normalize_barcode(part.barcode)
        with self._connect() as conn:
            existing = conn.execute("SELECT quantity FROM parts WHERE id = ?", (part.id,)).fetchone()
            if existing is None:
                raise ValueError(f"Part ID {part.id} does not exist.")
            old_qty = int(existing["quantity"])
            new_qty = int(part.quantity)
            conn.execute(
                """
                UPDATE parts
                SET barcode = ?, part_number = ?, name = ?, category = ?, brand = ?,
                    vehicle_compatibility = ?, rack_location = ?, cost_price = ?,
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
                        reference, note, created_at
                    )
                    VALUES (?, 'ADJUST', ?, ?, 'MANUAL_EDIT', 'Stock edited via part details', ?)
                    """,
                    (part.id, delta, new_qty, now),
                )

    def delete_part(self, part_id: int) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM parts WHERE id = ?", (part_id,))

    def delete_parts(self, part_ids: list[int]) -> int:
        """Delete multiple parts in a single transaction; returns count deleted."""
        unique_ids = [int(pid) for pid in dict.fromkeys(part_ids)]
        if not unique_ids:
            return 0
        placeholders = ",".join("?" for _ in unique_ids)
        with self._connect() as conn:
            cursor = conn.execute(
                f"DELETE FROM parts WHERE id IN ({placeholders})",
                unique_ids,
            )
            return int(cursor.rowcount)

    def get_part_by_id(self, part_id: int) -> Part | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM parts WHERE id = ?", (part_id,)).fetchone()
        return self._row_to_part(row) if row else None

    def get_part_by_barcode(self, code: str) -> Part | None:
        cleaned = (code or "").strip()
        if not cleaned:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM parts WHERE barcode = ? OR part_number = ? LIMIT 1",
                (cleaned, cleaned),
            ).fetchone()
        return self._row_to_part(row) if row else None

    def list_parts(
        self,
        search: str = "",
        category: str = "All",
        low_stock_only: bool = False,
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
        query += " ORDER BY name COLLATE NOCASE ASC"

        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [self._row_to_part(row) for row in rows]

    def get_categories(self) -> list[str]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT category FROM parts WHERE category != '' ORDER BY category COLLATE NOCASE"
            ).fetchall()
        return [row["category"] for row in rows]

    def generate_unique_barcode(self, prefix: str = "SS") -> str:
        """Generate a unique store barcode like SS000001."""
        with self._connect() as conn:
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
                    reference, note, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (part_id, movement_type, int(delta), new_qty, reference, note, now),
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
                        reference, note, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (pid, movement_type, int(delta), new_qty, reference, note, now),
                )
                refetched = conn.execute("SELECT * FROM parts WHERE id = ?", (pid,)).fetchone()
                updated_parts.append(self._row_to_part(refetched))
        return updated_parts

    def get_recent_movements(self, limit: int = 50) -> list[StockMovement]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT m.*, p.name AS part_name, COALESCE(p.barcode, '') AS barcode
                FROM stock_movements m
                JOIN parts p ON p.id = m.part_id
                ORDER BY m.id DESC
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
        row = conn.execute(
            "SELECT invoice_number FROM invoices WHERE invoice_number LIKE ? ORDER BY id DESC LIMIT 1",
            (f"{today_prefix}%",),
        ).fetchone()
        if row is None:
            return f"{today_prefix}0001"
        last_num = str(row["invoice_number"]).split("-")[-1]
        seq = int(last_num) + 1 if last_num.isdigit() else 1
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

        now = self._now_iso()
        with self._connect() as conn:
            # Verify stock availability and snapshot cost_price for all lines atomically
            part_costs: dict[int, float] = {}
            for item in cart_items:
                row = conn.execute(
                    "SELECT id, name, quantity, cost_price FROM parts WHERE id = ?",
                    (item.part_id,),
                ).fetchone()
                if row is None:
                    raise ValueError(f"Part '{item.name}' no longer exists.")
                avail = int(row["quantity"])
                if item.quantity <= 0:
                    raise ValueError(f"Invalid quantity for '{item.name}'.")
                if avail < item.quantity:
                    raise ValueError(
                        f"Insufficient stock for '{row['name']}': available {avail}, requested {item.quantity}."
                    )
                part_costs[item.part_id] = float(row["cost_price"])

            subtotal = round(sum(item.line_total for item in cart_items), 2)
            discount = max(0.0, min(float(overall_discount_amount), subtotal))
            taxable = max(0.0, subtotal - discount)
            tax_amt = round(taxable * (float(tax_percent) / 100.0), 2)
            grand_total = round(taxable + tax_amt, 2)
            invoice_no = self._next_invoice_number(conn)

            cursor = conn.execute(
                """
                INSERT INTO invoices (
                    invoice_number, customer_name, customer_phone, vehicle_info,
                    subtotal, discount_amount, tax_percent, tax_amount, grand_total,
                    payment_method, notes, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                ),
            )
            invoice_id = int(cursor.lastrowid)

            persisted_items: list[InvoiceItem] = []
            for item in cart_items:
                line_total = item.line_total
                unit_cost = part_costs.get(item.part_id, 0.0)
                item_cursor = conn.execute(
                    """
                    INSERT INTO invoice_items (
                        invoice_id, part_id, barcode, part_number, part_name,
                        quantity, unit_price, discount_percent, line_total, cost_price
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    )
                )
                # Deduct stock and record movement
                part_row = conn.execute(
                    "SELECT quantity FROM parts WHERE id = ?", (item.part_id,)
                ).fetchone()
                new_qty = int(part_row["quantity"]) - int(item.quantity)
                conn.execute(
                    "UPDATE parts SET quantity = ?, updated_at = ? WHERE id = ?",
                    (new_qty, now, item.part_id),
                )
                conn.execute(
                    """
                    INSERT INTO stock_movements (
                        part_id, movement_type, quantity_change, quantity_after,
                        reference, note, created_at
                    )
                    VALUES (?, 'SALE', ?, ?, ?, ?, ?)
                    """,
                    (
                        item.part_id,
                        -int(item.quantity),
                        new_qty,
                        invoice_no,
                        f"Sold to {customer_name.strip() or 'Walk-in Customer'}",
                        now,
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
        query += " ORDER BY id DESC LIMIT ?"
        params.append(limit)

        with self._connect() as conn:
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
        with self._connect() as conn:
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
        with self._connect() as conn:
            count_row = conn.execute("SELECT COUNT(*) AS cnt FROM invoices").fetchone()
            deleted = int(count_row["cnt"]) if count_row else 0
            conn.execute("DELETE FROM invoice_items")
            conn.execute("DELETE FROM invoices")
            conn.execute(
                """
                INSERT INTO settings (key, value) VALUES ('profit_reset_after_invoice_id', '0')
                ON CONFLICT(key) DO UPDATE SET value = '0'
                """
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
                WHERE created_at LIKE ? AND id > ?
                """,
                (f"{today_prefix}%", reset_after_id),
            ).fetchone()
            cogs_row = conn.execute(
                """
                SELECT COALESCE(SUM(ii.quantity * ii.cost_price), 0.0) AS total_cogs
                FROM invoice_items ii
                JOIN invoices inv ON inv.id = ii.invoice_id
                WHERE inv.created_at LIKE ? AND inv.id > ?
                """,
                (f"{today_prefix}%", reset_after_id),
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
                INSERT INTO profit_resets (reset_at, previous_profit, note)
                VALUES (?, ?, ?)
                """,
                (now, previous_profit, note.strip()),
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
        with self._connect() as conn:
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
        with self._connect() as conn:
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
        with self._connect() as conn:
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
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_path = dest_dir / f"ss_auto_parts_backup_{timestamp}.db"
        with sqlite3.connect(self.db_path) as src_conn, sqlite3.connect(backup_path) as dst_conn:
            src_conn.backup(dst_conn)
        return backup_path

    def restore_database(self, source_path: Path | str) -> None:
        src = Path(source_path)
        if not src.exists():
            raise FileNotFoundError(f"Backup file not found: {src}")
        self.backup_database()
        shutil.copy2(src, self.db_path)
