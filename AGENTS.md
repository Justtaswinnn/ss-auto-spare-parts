# SS AUTO SPARE PARTS — Project Context & Conventions

## Overview
Windows desktop inventory, barcode scanning, POS billing, and A5 receipt printing app for **SS AUTO SPARE PARTS**.
- **Stack:** Python 3.11 (`PySide6`, `sqlite3`, `pyserial`, `opencv-python`, `zxing-cpp`, `openpyxl`, `pytest`, `pyinstaller`) + **Inno Setup 6**.
- **Virtual Environment:** `.venv\Scripts\python.exe`

## Key Commands
- **Run tests:** `$env:QT_QPA_PLATFORM='offscreen'; .\.venv\Scripts\python.exe -m pytest -v`
- **Run app from source:** `.\.venv\Scripts\pythonw.exe main.py`
- **Rebuild standalone EXE:** `build_exe.bat` (outputs to `dist\SS Auto Spare Parts\SS Auto Spare Parts.exe` while preserving `store_data\`)
- **Build Windows installer:** `build_installer.bat` (uses `installer.iss` + Inno Setup 6 to output `installer_output\SS_Auto_Spare_Parts_Setup_vX.Y.Z.exe`)
- **Build Windows updater:** `build_updater.bat` (uses `updater.iss` + Inno Setup 6 to output `installer_output\SS_Auto_Spare_Parts_Updater_vX.Y.Z.exe` and preserves `store_data\`)
- **Publish GitHub release:** `publish_update.bat` (runs `scripts/release_to_github.py` to bump version, test, tag `vX.Y.Z`, and push so `.github/workflows/release.yml` builds & publishes the release)

## Project Structure
- `main.py` — App entry point; sets Windows `AppUserModelID`, `APP_STYLESHEET`, and custom icon.
- `app/config.py` — App defaults (`APP_VERSION = "1.1.0"`), `ASSETS_DIR`, and `get_data_dir()` (uses `<app_root>/store_data` when writable, falling back to `%LOCALAPPDATA%\SS Auto Spare Parts\store_data` if installed in a read-only folder like `Program Files`).
- `app/models.py` — `Part`, `StockMovement`, `CartItem`, `InvoiceItem`, `Invoice`, `ProfitResetRecord`.
- `app/database.py` — SQLite manager (`parts`, `stock_movements`, `invoices`, `invoice_items`, `profit_resets`, `update_history`, `sync_tombstones`, `settings`), smart cross-PC merge (`export_sync_snapshot`, `merge_sync_snapshot`), bulk operations (`bulk_adjust_stock`, `delete_parts`), PBKDF2-HMAC-SHA256 profit-reset password protection, and `clear_recent_invoices()` (auto-backs up DB first).
- `app/cloud_sync.py` — Private GitHub Gist synchronization (`ss_auto_parts_sync.json`) for parts, stock, invoices, profit resets, and store settings.
- `app/barcode_service.py` — USB Keyboard Wedge (`KeyboardWedgeBuffer`, `GlobalWedgeFilter`), USB Serial COM (`SerialScannerWorker`), and Webcam (`CameraScannerWorker` via OpenCV + `zxing-cpp`), plus Code 128 label rendering.
- `app/import_export.py` — CSV & `.xlsx` import/export for parts, invoices, and stock movements.
- `app/receipt_printer.py` — A5 Portrait (`148 x 210 mm`, `8mm` margins) HTML receipt layout, Print Preview (`show_receipt_preview`), and PDF export (`save_receipt_pdf`) via `_paint_document_a5()`.
- `app/updater.py` — Online updates (manifest JSON, GitHub Releases API, direct `.zip`) and offline USB updates (`.zip` or folder, plus `build_usb_update_package()`). Never overwrites `store_data/` or `.venv/`.
- `app/ui/` — Sidebar `MainWindow` (`main_window.py`), `theme.py` (stylesheet + SVG icons + `app_icon.ico` generator), `widgets.py` (`SectionCard`, `StatTile`, `ConfirmDangerDialog`), `dashboard_tab.py`, `inventory_tab.py` (multi-select checkboxes + `ExtendedSelection` + bulk actions), `scan_tab.py`, `billing_tab.py`, `sync_tab.py`, `updates_tab.py`, `settings_tab.py`, `part_dialog.py`.
- `tests/` — `test_database.py`, `test_barcode_service.py`, `test_cloud_sync.py`, `test_import_export.py`, `test_updater.py`.

## Important Conventions & Guardrails
- **Preserve store data:** Never delete `dist\SS Auto Spare Parts\store_data\` when rebuilding, and never bundle `store_data` into `installer.iss` or USB update packages.
- **UI styling:** Use `SectionCard` / `StatTile` and button `variant` properties (`primary`, `success`, `warning`, `danger`, `danger-solid`) defined in `app/ui/theme.py` rather than `QGroupBox`. Escape literal `&` as `&&` in Qt widget/tab titles.
- **Printing:** Always route A5 printing/PDF through `_paint_document_a5()` in `app/receipt_printer.py` rather than raw `QTextDocument.print_()`, which overflows A5 on Windows DPI scaling.
- **Destructive actions:** Keep `Today's Profit` reset password-protected and `Clear Invoices` guarded by `ConfirmDangerDialog` + automatic DB backup.
