# SS AUTO SPARE PARTS — Inventory, Barcode & Billing App

A Windows desktop application for **SS AUTO SPARE PARTS** to track spare parts inventory, scan barcodes from multiple scanner types, bill customers, print/PDF receipts, and import/export spreadsheets.

## Features
- **Dashboard**: Total SKUs, stock valuation, low-stock alerts, today's sales, today's profit (with a password-protected reset button & audit log for testing), and recent stock movement log.
- **Inventory Catalog**: Track Barcode, OEM Part No., Name, Category, Brand, Vehicle Compatibility, Rack/Bin Location, Cost/Sell Price, Quantity, and Minimum Stock threshold.
- **3 Barcode Scanner Modes**:
  1. **USB Keyboard Wedge**: Plug-and-play scanners that type the barcode + Enter work anywhere in the app (global capture or focused input box).
  2. **USB Serial / Virtual COM Port**: Connect scanners configured in Serial/RS-232/COM mode under **Barcode Scan Hub** (configurable port & baudrate, optional auto-connect on startup).
  3. **Webcam / Camera Scanning**: Live video barcode scanning via OpenCV + ZXing-C++ (supports EAN-13, UPC, Code 128, Code 39, QR, DataMatrix, etc.).
- **Billing & Receipts**: Scan items into a cart, apply item/bill discounts & GST/tax, print receipts, save PDF receipts, and search invoice history.
- **Import / Export & Backups**: Import/export parts in CSV and Excel (`.xlsx`), export invoices to Excel, configure the Profit Reset password, and create/restore SQLite database backups in `store_data/`.
- **Multi-PC Cloud Sync (Private GitHub Gist)**: Sync newly added parts, stock levels, invoices, and today's profit securely between your Store PC and Owner/Home PC via a Secret (Private) GitHub Gist.
- **Updates (GitHub Auto-Update & USB)**: Automatically checks `Justtaswinnn/ss-auto-spare-parts` on GitHub Releases when opened, shows an in-app update banner, and supports one-click **Update Now & Restart** (plus USB `.zip`/folder offline updates and `publish_update.bat` for pushing new GitHub releases).

## Running the App
Double-click **SS Auto Spare Parts** (`SS Auto Spare Parts.lnk` or `dist\SS Auto Spare Parts\SS Auto Spare Parts.exe`), or launch **SS Auto Spare Parts** from the Windows Start Menu — no batch script or terminal window is needed.

## Rebuilding the Standalone Windows `.exe`
Run `build_exe.bat` whenever you modify source files and want to rebuild `dist\SS Auto Spare Parts\SS Auto Spare Parts.exe`.
