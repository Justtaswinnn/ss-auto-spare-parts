"""Database unit tests for SS AUTO SPARE PARTS."""

from pathlib import Path
import pytest

from app.database import DatabaseManager
from app.models import CartItem, Part


def test_parts_crud_and_lookup(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "test.db")
    part_id = db.add_part(
        Part(
            barcode="8901234567890",
            part_number="BP-101",
            name="Front Brake Pad Set",
            category="Brakes",
            brand="Bosch",
            vehicle_compatibility="Swift 2020",
            rack_location="A-1",
            cost_price=650.0,
            selling_price=950.0,
            quantity=10,
            min_stock=3,
        )
    )

    by_barcode = db.get_part_by_barcode("8901234567890")
    assert by_barcode is not None
    assert by_barcode.id == part_id
    assert by_barcode.name == "Front Brake Pad Set"

    by_part_no = db.get_part_by_barcode("BP-101")
    assert by_part_no is not None
    assert by_part_no.id == part_id

    by_part_no.selling_price = 990.0
    by_part_no.quantity = 12
    db.update_part(by_part_no)

    updated = db.get_part_by_id(part_id)
    assert updated is not None
    assert updated.selling_price == 990.0
    assert updated.quantity == 12

    db.delete_part(part_id)
    assert db.get_part_by_id(part_id) is None


def test_stock_adjustments_and_low_stock(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "test.db")
    pid = db.add_part(
        Part(barcode="SS000001", name="Oil Filter", quantity=5, min_stock=3)
    )

    after_in = db.adjust_stock(pid, 4, movement_type="IN", reference="PO-1")
    assert after_in.quantity == 9
    assert not after_in.is_low_stock

    after_out = db.adjust_stock(pid, -6, movement_type="OUT", reference="ISSUE-1")
    assert after_out.quantity == 3
    assert after_out.is_low_stock

    with pytest.raises(ValueError, match="Insufficient stock"):
        db.adjust_stock(pid, -10, movement_type="OUT")

    low_items = db.list_parts(low_stock_only=True)
    assert len(low_items) == 1
    assert low_items[0].id == pid


def test_invoice_creation_deducts_stock_and_records_movement(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "test.db")
    pid = db.add_part(
        Part(
            barcode="1122334455",
            part_number="SP-99",
            name="Iridium Spark Plug",
            cost_price=200.0,
            selling_price=350.0,
            quantity=8,
            min_stock=2,
        )
    )

    cart = [
        CartItem(
            part_id=pid,
            barcode="1122334455",
            part_number="SP-99",
            name="Iridium Spark Plug",
            unit_price=350.0,
            quantity=3,
            max_available=8,
            discount_percent=10.0,
        )
    ]
    invoice = db.create_invoice(
        cart_items=cart,
        customer_name="Rahul Motors",
        customer_phone="9876543210",
        vehicle_info="Baleno",
        overall_discount_amount=45.0,
        tax_percent=18.0,
        payment_method="UPI",
    )

    # 3 * 350 * 0.9 = 945.00; 945 - 45 = 900.00; tax 18% = 162.00; grand = 1062.00
    assert invoice.subtotal == 945.0
    assert invoice.discount_amount == 45.0
    assert invoice.tax_amount == 162.0
    assert invoice.grand_total == 1062.0
    assert len(invoice.items) == 1

    part_after = db.get_part_by_id(pid)
    assert part_after is not None
    assert part_after.quantity == 5

    summary = db.get_dashboard_summary()
    assert summary["total_skus"] == 1
    assert summary["today_invoices"] == 1
    assert summary["today_sales"] == 1062.0

    backup = db.backup_database(tmp_path / "backups")
    assert backup.exists()


def test_todays_profit_and_password_protected_reset(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "profit.db")
    pid = db.add_part(
        Part(
            barcode="PRF-001",
            name="Brake Rotor",
            cost_price=500.0,
            selling_price=800.0,
            quantity=10,
        )
    )

    assert not db.has_profit_reset_password()
    with pytest.raises(ValueError, match="No profit reset password"):
        db.reset_todays_profit("1234")

    db.set_profit_reset_password("secret99")
    assert db.has_profit_reset_password()
    assert db.verify_profit_reset_password("secret99")
    assert not db.verify_profit_reset_password("wrong")

    # Changing password requires current password
    with pytest.raises(ValueError, match="Current password is incorrect"):
        db.set_profit_reset_password("newpass1", current_password="wrong")
    db.set_profit_reset_password("newpass1", current_password="secret99")

    # Test sale #1: 2 * 800 = 1600 revenue, 2 * 500 = 1000 cost -> 600 profit
    db.create_invoice(
        [
            CartItem(
                part_id=pid,
                barcode="PRF-001",
                part_number="",
                name="Brake Rotor",
                unit_price=800.0,
                quantity=2,
                max_available=10,
            )
        ],
        tax_percent=18.0,
    )
    summary = db.get_dashboard_summary()
    assert summary["today_profit"] == 600.0

    # Wrong password cannot reset
    with pytest.raises(ValueError, match="Incorrect password"):
        db.reset_todays_profit("badpass", note="Attempt")
    assert db.get_dashboard_summary()["today_profit"] == 600.0

    # Correct password resets Today's Profit to 0 and records history
    prev = db.reset_todays_profit("newpass1", note="Finished testing")
    assert prev == 600.0
    after_reset = db.get_dashboard_summary()
    assert after_reset["today_profit"] == 0.0
    assert after_reset["profit_reset_at"] != ""

    history = db.get_profit_reset_history()
    assert len(history) == 1
    assert history[0].previous_profit == 600.0
    assert history[0].note == "Finished testing"

    # Subsequent real sale after reset (even within same second) counts toward new Today's Profit
    db.create_invoice(
        [
            CartItem(
                part_id=pid,
                barcode="PRF-001",
                part_number="",
                name="Brake Rotor",
                unit_price=800.0,
                quantity=1,
                max_available=8,
            )
        ],
        tax_percent=0.0,
    )
    assert db.get_dashboard_summary()["today_profit"] == 300.0


def test_clear_recent_invoices_creates_backup_and_clears(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "clear_inv.db")
    pid = db.add_part(
        Part(barcode="CLR-1", name="Oil Seal", cost_price=50.0, selling_price=120.0, quantity=6)
    )
    db.create_invoice(
        [
            CartItem(
                part_id=pid,
                barcode="CLR-1",
                part_number="",
                name="Oil Seal",
                unit_price=120.0,
                quantity=2,
                max_available=6,
            )
        ]
    )
    assert len(db.list_invoices()) == 1

    deleted = db.clear_recent_invoices()
    assert deleted == 1
    assert len(db.list_invoices()) == 0
    # Backup created automatically inside tmp_path/backups
    backups = list((tmp_path / "backups").glob("ss_auto_parts_backup_*.db"))
    assert len(backups) >= 1
    # Stock count remains unchanged (4 left)
    part = db.get_part_by_id(pid)
    assert part is not None
    assert part.quantity == 4


def test_bulk_stock_adjustment_and_bulk_delete(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "bulk.db")
    p1 = db.add_part(Part(barcode="BLK-1", name="Part One", quantity=10))
    p2 = db.add_part(Part(barcode="BLK-2", name="Part Two", quantity=2))

    # Bulk stock in +5 on both
    updated = db.bulk_adjust_stock([p1, p2], 5, movement_type="IN", reference="BULK")
    assert [p.quantity for p in updated] == [15, 7]

    # Bulk stock out -10 fails and rolls back p1 atomically because p2 only has 7
    with pytest.raises(ValueError, match="Insufficient stock for 'Part Two'"):
        db.bulk_adjust_stock([p1, p2], -10, movement_type="OUT", reference="BULK")
    assert db.get_part_by_id(p1).quantity == 15
    assert db.get_part_by_id(p2).quantity == 7

    # Bulk delete both
    deleted = db.delete_parts([p1, p2])
    assert deleted == 2
    assert db.list_parts() == []


def test_get_data_dir_fallback_when_app_root_readonly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.config as cfg

    ro_root = tmp_path / "ProgramFilesApp"
    ro_root.mkdir()
    local_app = tmp_path / "LocalAppData"
    monkeypatch.setattr(cfg, "get_app_root", lambda: ro_root)
    monkeypatch.setattr(cfg, "_is_writable_dir", lambda _d: False)
    monkeypatch.setenv("LOCALAPPDATA", str(local_app))

    data_dir = cfg.get_data_dir()
    assert data_dir == local_app / "SS Auto Spare Parts" / "store_data"
    assert data_dir.is_dir()


def test_legacy_database_upgrade_preserves_parts_and_backfills_github_url(
    tmp_path: Path,
) -> None:
    import sqlite3
    from app.config import DEFAULT_SETTINGS

    legacy_db = tmp_path / "legacy.db"
    conn = sqlite3.connect(legacy_db)
    conn.executescript(
        """
        CREATE TABLE parts (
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
        CREATE TABLE stock_movements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            part_id INTEGER NOT NULL,
            movement_type TEXT NOT NULL,
            quantity_change INTEGER NOT NULL,
            quantity_after INTEGER NOT NULL,
            reference TEXT DEFAULT '',
            note TEXT DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE invoices (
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
        CREATE TABLE invoice_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            invoice_id INTEGER NOT NULL,
            part_id INTEGER,
            barcode TEXT DEFAULT '',
            part_number TEXT DEFAULT '',
            part_name TEXT NOT NULL,
            quantity INTEGER NOT NULL,
            unit_price REAL NOT NULL,
            discount_percent REAL NOT NULL DEFAULT 0.0,
            line_total REAL NOT NULL
        );
        CREATE TABLE settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        INSERT INTO parts (
            barcode, part_number, name, category, brand, vehicle_compatibility,
            rack_location, cost_price, selling_price, quantity, min_stock, notes,
            created_at, updated_at
        ) VALUES (
            'OLD-100', 'OEM-1', 'Clutch Cable', 'Clutch & Transmission', 'Minda',
            'Alto', 'R-1', 120.0, 220.0, 14, 3, 'Existing item',
            '2026-11-28 10:00:00', '2026-11-28 10:00:00'
        );
        INSERT INTO settings (key, value) VALUES ('store_name', 'SS AUTO SPARE PARTS');
        INSERT INTO settings (key, value) VALUES ('update_manifest_url', '');
        """
    )
    conn.commit()
    conn.close()

    upgraded = DatabaseManager(legacy_db)
    part = upgraded.get_part_by_barcode("OLD-100")
    assert part is not None
    assert part.name == "Clutch Cable"
    assert part.quantity == 14
    assert part.cost_price == 120.0
    assert upgraded.get_setting("update_manifest_url") == DEFAULT_SETTINGS["update_manifest_url"]


def test_mrp_profit_calculation_and_legacy_negative_cost_migration(tmp_path: Path) -> None:
    import sqlite3
    from datetime import datetime

    # 1. Fresh DB: Buy Cost=500, MRP=1000, Sell=850 -> positive profit +350 (never negative)
    db = DatabaseManager(tmp_path / "mrp_profit.db")
    pid = db.add_part(
        Part(
            barcode="MRP-1",
            name="Shock Absorber",
            cost_price=500.0,
            mrp=1000.0,
            selling_price=850.0,
            quantity=5,
        )
    )
    inv = db.create_invoice(
        [
            CartItem(
                part_id=pid,
                barcode="MRP-1",
                part_number="",
                name="Shock Absorber",
                unit_price=850.0,
                quantity=2,
                max_available=5,
                cost_price=500.0,
                mrp=1000.0,
            )
        ],
        tax_percent=18.0,
    )
    assert inv.actual_total == pytest.approx(2000.0)
    assert inv.items[0].effective_discount_percent == pytest.approx(15.0)
    assert db.get_dashboard_summary()["today_profit"] == pytest.approx(700.0)

    # Selling price above MRP must be blocked on both Part CRUD and checkout
    with pytest.raises(ValueError, match="cannot exceed MRP"):
        db.add_part(Part(name="Overpriced", cost_price=400.0, mrp=900.0, selling_price=950.0, quantity=2))
    with pytest.raises(ValueError, match="cannot exceed MRP"):
        db.create_invoice(
            [CartItem(pid, "MRP-1", "", "Shock Absorber", unit_price=1100.0, quantity=1)]
        )

    # 2. Pre-MRP DB migration: legacy rows where MRP was entered into cost_price (> selling_price)
    legacy_path = tmp_path / "legacy_mrp.db"
    today_ts = datetime.now().strftime("%Y-%m-%d 10:00:00")
    conn = sqlite3.connect(legacy_path)
    conn.executescript(
        f"""
        CREATE TABLE parts (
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
        CREATE TABLE stock_movements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            part_id INTEGER NOT NULL,
            movement_type TEXT NOT NULL,
            quantity_change INTEGER NOT NULL,
            quantity_after INTEGER NOT NULL,
            reference TEXT DEFAULT '',
            note TEXT DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE invoices (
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
        CREATE TABLE invoice_items (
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
            cost_price REAL NOT NULL DEFAULT 0.0
        );
        CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        INSERT INTO parts (barcode, name, cost_price, selling_price, quantity, created_at, updated_at)
        VALUES ('LEG-MRP', 'Clutch Kit', 1000.0, 850.0, 5, '{today_ts}', '{today_ts}');
        INSERT INTO invoices (invoice_number, subtotal, grand_total, created_at)
        VALUES ('INV-LEG-1', 850.0, 850.0, '{today_ts}');
        INSERT INTO invoice_items (invoice_id, part_id, barcode, part_name, quantity, unit_price, discount_percent, line_total, cost_price)
        VALUES (1, 1, 'LEG-MRP', 'Clutch Kit', 1, 850.0, 0.0, 850.0, 1000.0);
        """
    )
    conn.commit()
    conn.close()

    migrated = DatabaseManager(legacy_path)
    migrated_part = migrated.get_part_by_barcode("LEG-MRP")
    assert migrated_part is not None
    assert migrated_part.mrp == pytest.approx(1000.0)
    assert migrated_part.cost_price == pytest.approx(0.0)
    # Historical invoice keeps MRP=1000 while eliminating false minus profit (-150)
    migrated_inv = migrated.get_invoice_with_items(1)
    assert migrated_inv is not None
    assert migrated_inv.actual_total == pytest.approx(1000.0)
    assert migrated.get_dashboard_summary()["today_profit"] >= 0.0
