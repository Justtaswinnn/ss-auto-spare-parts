"""Application configuration and default settings for SS AUTO SPARE PARTS."""

import os
from pathlib import Path
import sys


def get_app_root() -> Path:
    """Return the application installation or source root directory."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def _is_writable_dir(directory: Path) -> bool:
    """Return True if the target directory (or existing store_data) is writable."""
    probe_dir = (directory / "store_data") if (directory / "store_data").exists() else directory
    try:
        probe_dir.mkdir(parents=True, exist_ok=True)
        probe_file = probe_dir / ".ss_write_test"
        probe_file.write_text("ok", encoding="utf-8")
        probe_file.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def get_data_dir() -> Path:
    """
    Return the writable data directory for SQLite DB, backups, and exports.

    Uses <app_root>/store_data when writable (portable / user-local install),
    and falls back to %LOCALAPPDATA%/SS Auto Spare Parts/store_data when
    installed into a read-only location such as Program Files.
    """
    app_root = get_app_root()
    if _is_writable_dir(app_root):
        return app_root / "store_data"
    local_app_data = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    fallback = local_app_data / "SS Auto Spare Parts" / "store_data"
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def get_resource_root() -> Path:
    """Return the read-only bundle root where assets/ live."""
    meipass = getattr(sys, "_MEIPASS", None)
    if getattr(sys, "frozen", False) and meipass:
        return Path(meipass)
    return get_app_root()


ASSETS_DIR = get_resource_root() / "assets"


APP_NAME = "SS AUTO SPARE PARTS"
APP_SUBTITLE = "Inventory, Barcode & Billing System"
APP_VERSION = "1.3.7"

DATA_DIR = get_data_dir()
DB_PATH = DATA_DIR / "ss_auto_parts.db"
BACKUP_DIR = DATA_DIR / "backups"
EXPORTS_DIR = DATA_DIR / "exports"

DEFAULT_SETTINGS: dict[str, str] = {
    "store_name": "SS AUTO SPARE PARTS",
    "store_address": "Main Auto Market Road",
    "store_phone": "",
    "store_gstin": "",
    "currency_symbol": "₹",
    "tax_percent": "18.0",
    "receipt_footer": "Thank you for shopping at SS AUTO SPARE PARTS!",
    "receipt_bill_title": "TAX INVOICE",
    "receipt_show_bill_title": "1",
    "receipt_terms": "Goods once sold will not be taken back. Subject to local jurisdiction.",
    "receipt_paper_size": "A5",
    "receipt_a5_on_a4": "1",
    "receipt_show_actual_amount": "1",
    "receipt_default_printer": "",
    "receipt_auto_print_mode": "ask",
    "receipt_default_copies": "1",
    "app_theme": "classic_blue",
    "serial_port": "",
    "serial_baudrate": "9600",
    "serial_autoconnect": "0",
    "camera_index": "0",
    "wedge_global_capture": "1",
    "beep_on_scan": "1",
    "profit_reset_password_hash": "",
    "profit_reset_at": "",
    "update_manifest_url": "https://api.github.com/repos/Justtaswinnn/ss-auto-spare-parts/releases/latest",
    "auto_check_updates": "1",
    "github_token": "",
    "skipped_update_version": "",
    "last_update_check": "",
    "sync_github_token": "",
    "sync_gist_id": "",
    "sync_device_name": "",
    "sync_device_id": "",
    "sync_auto_enabled": "1",
    "sync_interval_seconds": "3",
    "sync_last_at": "",
    "sync_last_status": "Not configured",
    "sync_last_etag": "",
    "sync_last_digest": "",
    "store_settings_updated_at": "",
}

SYNCABLE_STORE_SETTINGS_KEYS: tuple[str, ...] = (
    "store_name",
    "store_address",
    "store_phone",
    "store_gstin",
    "currency_symbol",
    "tax_percent",
    "receipt_footer",
    "receipt_bill_title",
    "receipt_show_bill_title",
    "receipt_terms",
    "receipt_paper_size",
    "receipt_show_actual_amount",
)

SYNCABLE_SETTINGS_KEYS: tuple[str, ...] = SYNCABLE_STORE_SETTINGS_KEYS + (
    "profit_reset_password_hash",
    "wedge_global_capture",
    "beep_on_scan",
    "serial_baudrate",
    "update_manifest_url",
    "auto_check_updates",
    "skipped_update_version",
    "sync_interval_seconds",
)

DEFAULT_CATEGORIES = [
    "Engine",
    "Brakes",
    "Filters",
    "Electrical",
    "Suspension & Steering",
    "Clutch & Transmission",
    "Cooling System",
    "Lubricants & Fluids",
    "Body & Lighting",
    "Bearings & Seals",
    "Belts & Hoses",
    "Accessories",
    "General",
]
