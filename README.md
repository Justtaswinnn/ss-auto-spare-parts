<div align="center">
  <img src="assets/app_icon.png" alt="SS Auto Spare Parts Logo" width="88" />
  <h1>SS AUTO SPARE PARTS</h1>
  <p><strong>Windows Desktop Inventory, Barcode POS &amp; Multi-PC Cloud Sync System</strong></p>

  <p>
    <a href="https://github.com/Justtaswinnn/ss-auto-spare-parts/releases/latest">
      <img src="https://img.shields.io/github/v/release/Justtaswinnn/ss-auto-spare-parts?label=Latest%20Release&color=2563EB" alt="Latest Release" />
    </a>
    <a href="https://github.com/Justtaswinnn/ss-auto-spare-parts/actions/workflows/release.yml">
      <img src="https://github.com/Justtaswinnn/ss-auto-spare-parts/actions/workflows/release.yml/badge.svg" alt="Build & Release" />
    </a>
    <img src="https://img.shields.io/badge/Platform-Windows%2010%2F11-0EA5E9" alt="Windows 10/11" />
    <img src="https://img.shields.io/badge/Python-3.11%20%7C%20PySide6-059669" alt="Python 3.11 & PySide6" />
  </p>
</div>

---

## Overview

**SS AUTO SPARE PARTS** is a desktop store management application built with Python and PySide6 for spare parts shops. It combines fast catalog search, multi-mode barcode scanning, A5 GST invoice printing, instant two-PC Cloud Sync via a Private GitHub Gist, and one-click in-app updates.

---

## Key Features

- **Live Store Dashboard**
  - Tracks total SKUs, stock valuation (cost & retail), low-stock alerts, today's sales, today's profit (with a password-protected reset and audit log), and recent stock movements.
- **Parts Catalog & New-Item Indicator**
  - Manages Barcode, OEM Part Number, Name, Category, Brand, Vehicle Compatibility, Rack/Bin Location, Cost Price, Selling Price, Quantity, and Minimum Stock threshold.
  - Highlights newly added or synced-in parts with a **blue dot badge** in both the sidebar (`Parts Catalog`) and table rows until edited or marked seen.
  - Supports multi-select checkboxes, bulk Stock In / Stock Out / Delete, direct Add-to-Bill, and CSV / Excel (`.xlsx`) import & export.
- **3-Mode Barcode Scanning**
  - **USB Keyboard Wedge:** Global plug-and-play capture across Dashboard, Catalog, Billing, or Scan Hub.
  - **USB Serial / Virtual COM:** Background RS-232/COM worker with configurable port, baud rate, and startup auto-connect.
  - **Webcam Scanner:** Live OpenCV + ZXing-C++ decoding for EAN-13, UPC, Code 128, Code 39, QR, and DataMatrix barcodes, plus printable Code 128 label generation.
- **Billing & A5 Receipts**
  - Scan parts into the billing cart, apply per-item or bill-wide discounts and GST/tax, export invoices to Excel, preview/print **A5 portrait** receipts, or save PDFs.
- **Instant Multi-PC Cloud Sync**
  - Synchronizes parts, stock movements, invoices, profit resets, and store settings between PCs via a **Secret (Private) GitHub Gist**.
  - Pushes edits within ~200 ms and checks remote changes every 3 seconds using HTTP `ETag` (`304 Not Modified`) conditional requests.
- **Built-In Auto-Updater & USB Offline Updates**
  - Checks GitHub Releases automatically on launch and supports one-click **Update Now & Restart**, plus offline USB `.zip`/folder updates that automatically back up and preserve `store_data/`.

---

## Installation (Windows)

1. Download the latest **`SS_Auto_Spare_Parts_Setup_vX.Y.Z.exe`** (fresh install) or **`SS_Auto_Spare_Parts_Updater_vX.Y.Z.exe`** (upgrade without overwriting store data) from [GitHub Releases](https://github.com/Justtaswinnn/ss-auto-spare-parts/releases/latest).
2. Run the installer and launch **SS Auto Spare Parts** from the Start Menu or Desktop shortcut.

---

## Running from Source & Testing

```powershell
# 1. Create & activate a Python 3.11 virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Install dependencies
pip install -r requirements.txt

# 3. Launch the application
python main.py

# 4. Run the test suite
$env:QT_QPA_PLATFORM = "offscreen"
pytest -v
```

---

## Project Structure

```text
├── .github/workflows/   # Automated Windows build, test & release pipeline
├── app/
│   ├── ui/              # PySide6 pages, dialogs, theme & A5 widgets
│   ├── barcode_service.py
│   ├── cloud_sync.py    # Private GitHub Gist ETag sync engine
│   ├── config.py        # Paths, version & default settings
│   ├── database.py      # SQLite schema, migrations, backups & merge logic
│   ├── import_export.py # CSV & Excel (.xlsx) catalog/invoice I/O
│   ├── models.py        # Part, Invoice, CartItem & audit dataclasses
│   ├── receipt_printer.py
│   └── updater.py       # Online GitHub Releases & USB offline updater
├── assets/              # App icons (.ico / .png)
├── packaging/           # Inno Setup scripts (installer.iss, updater.iss)
├── scripts/             # Release helper script
├── tests/               # Pytest unit & offscreen UI tests
├── main.py              # Application entry point
└── requirements.txt
```
