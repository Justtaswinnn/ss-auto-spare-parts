"""Regression tests for backend security, updater, import/export, barcode, and receipt fixes."""

from __future__ import annotations

import csv
import io
import json
import sqlite3
import sys
import types
import zipfile
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent, QWindow
from PySide6.QtWidgets import QApplication, QLineEdit

from app import barcode_service
from app.barcode_service import CameraScannerWorker, GlobalWedgeFilter
from app.config import APP_VERSION
from app.database import DatabaseManager
from app.import_export import import_parts_from_file
from app.models import Invoice, InvoiceItem, Part
from app.receipt_printer import build_receipt_html, save_receipt_pdf
from app.updater import (
    _safe_relpath,
    apply_update_from_source,
    build_usb_update_package,
    check_online_update,
    finalize_pending_update_history,
)


def test_dpapi_protects_tokens_at_rest_and_migrates_legacy_plaintext(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "sec_tokens.db"
    db = DatabaseManager(db_path)
    db.update_settings(
        {
            "sync_github_token": "ghp_sync_secret_999",
            "github_token": "ghp_update_secret_888",
        }
    )
    assert db.get_setting("sync_github_token") == "ghp_sync_secret_999"
    assert db.get_setting("github_token") == "ghp_update_secret_888"

    if sys.platform == "win32":
        conn = sqlite3.connect(db_path)
        raw_sync = conn.execute(
            "SELECT value FROM settings WHERE key='sync_github_token'"
        ).fetchone()[0]
        raw_upd = conn.execute(
            "SELECT value FROM settings WHERE key='github_token'"
        ).fetchone()[0]
        conn.close()
        assert raw_sync.startswith("dpapi:")
        assert raw_upd.startswith("dpapi:")
        assert "ghp_sync_secret_999" not in raw_sync

        # Legacy plaintext tokens in SQLite migrate automatically on DatabaseManager init
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES ('sync_github_token', 'ghp_legacy_plain')"
        )
        conn.commit()
        conn.close()

        reopened = DatabaseManager(db_path)
        assert reopened.get_setting("sync_github_token") == "ghp_legacy_plain"
        conn = sqlite3.connect(db_path)
        migrated_raw = conn.execute(
            "SELECT value FROM settings WHERE key='sync_github_token'"
        ).fetchone()[0]
        conn.close()
        assert migrated_raw.startswith("dpapi:")


def test_updater_path_scheme_guards_assets_null_and_frozen_swap_finalization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for bad in ("/etc/passwd", "\\windows\\win.ini", "C:drive_rel.txt", "../escape"):
        assert _safe_relpath(bad) is None

    # Non-HTTPS URL in manifest must be rejected
    bad_manifest = json.dumps(
        {"version": "2.0.0", "download_url": "ftp://example.com/update.zip"}
    ).encode("utf-8")

    class _Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr("urllib.request.urlopen", lambda *_a, **_kw: _Resp(bad_manifest))
    with pytest.raises(ValueError, match="http://"):
        check_online_update("https://example.com/manifest.json")

    # GitHub JSON with assets: null must not crash with TypeError
    null_assets_release = json.dumps(
        {"tag_name": "v2.0.0", "body": "Notes", "assets": None}
    ).encode("utf-8")
    monkeypatch.setattr("urllib.request.urlopen", lambda *_a, **_kw: _Resp(null_assets_release))
    with pytest.raises(ValueError, match="downloadable .zip asset"):
        check_online_update("https://api.github.com/repos/o/r/releases/latest")

    # Frozen build_usb_update_package & frozen swap .bat + finalize_pending_update_history
    frozen_root = tmp_path / "frozen_app"
    (frozen_root / "_internal").mkdir(parents=True)
    (frozen_root / "store_data").mkdir()
    fake_exe = frozen_root / "SS Auto Spare Parts.exe"
    fake_exe.write_bytes(b"OLDEXE")
    (frozen_root / "_internal" / "runtime.dll").write_bytes(b"DLL")
    (frozen_root / "store_data" / "store.db").write_bytes(b"KEEP_ME")

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(fake_exe))
    monkeypatch.setattr("app.updater.get_app_root", lambda: frozen_root)

    pkg_zip = build_usb_update_package(tmp_path / "usb_frozen.zip", version="2.1.0")
    with zipfile.ZipFile(pkg_zip) as zf:
        names = set(zf.namelist())
        assert "SS Auto Spare Parts.exe" in names
        assert "_internal/runtime.dll" in names
        assert not any(n.startswith("store_data") for n in names)

    data_dir = tmp_path / "data_dir"
    data_dir.mkdir()
    db = DatabaseManager(data_dir / "ss_auto_parts.db")
    update_zip = tmp_path / "update_v2.zip"
    with zipfile.ZipFile(update_zip, "w") as zf:
        zf.writestr(
            "update_manifest.json",
            json.dumps({"version": "2.1.0", "release_notes": "Frozen test"}),
        )
        zf.writestr("SS Auto Spare Parts.exe", b"NEWEXE")

    res = apply_update_from_source(update_zip, db, app_root=frozen_root, source_type="online")
    assert res.pending_frozen_swap is True
    assert res.swap_script_path
    bat_text = Path(res.swap_script_path).read_text(encoding="utf-8")
    assert "ping -n 2 127.0.0.1 >nul" in bat_text
    assert "timeout " not in bat_text
    assert bat_text.index("if errorlevel 1 exit /b 1") < bat_text.index("rmdir")

    # Simulate restart after swap script wrote pending_update_applied.json
    pending_json = data_dir / "update_staging" / "pending_update.json"
    applied_marker = data_dir / "pending_update_applied.json"
    applied_marker.write_text(pending_json.read_text(encoding="utf-8"), encoding="utf-8")
    assert finalize_pending_update_history(db) is True
    assert not applied_marker.exists()
    hist = db.get_update_history()
    assert hist and hist[0]["to_version"] == "2.1.0"
    assert hist[0]["from_version"] == APP_VERSION


def test_atomic_csv_import_and_explicit_zero_mrp(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "imp.db")

    # 1. Explicit MRP=0 must be preserved (not replaced by fallback)
    ok_csv = tmp_path / "ok.csv"
    with ok_csv.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["Barcode", "Name", "Cost Price", "MRP", "Selling Price", "Quantity"])
        w.writerow(["Z-1", "Oil Seal", "50", "0", "90", "4"])
    summary = import_parts_from_file(db, ok_csv)
    assert summary["added"] == 1
    part = db.get_part_by_barcode("Z-1")
    assert part is not None
    assert part.mrp == pytest.approx(0.0)

    # 2. Corrupt "inf" qty safely defaults to 0 without crashing; DB error on row 2 rolls back row 1 atomically
    inf_csv = tmp_path / "inf_safe.csv"
    with inf_csv.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["Barcode", "Name", "Cost Price", "MRP", "Selling Price", "Quantity"])
        w.writerow(["INF-1", "Inf Safe Item", "10", "50", "40", "inf"])
    assert import_parts_from_file(db, inf_csv)["added"] == 1
    assert db.get_part_by_barcode("INF-1").quantity == 0

    bad_csv = tmp_path / "atomic_fail.csv"
    with bad_csv.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["Barcode", "Name", "Cost Price", "MRP", "Selling Price", "Quantity"])
        w.writerow(["ATOMIC-1", "Valid Row Should Rollback", "10", "50", "40", "2"])
        w.writerow(["ATOMIC-2", "Invalid Sell > MRP", "10", "50", "90", "3"])
    with pytest.raises(ValueError, match="MRP"):
        import_parts_from_file(db, bad_csv)
    assert db.get_part_by_barcode("ATOMIC-1") is None


def test_global_wedge_ignores_non_widget_qwindow_and_camera_cooldown_per_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = QApplication.instance() or QApplication([])
    flt = GlobalWedgeFilter()
    flt.enabled = True
    detected: list[str] = []
    flt.barcode_detected.connect(detected.append)

    win = QWindow()
    w_edit = QLineEdit()
    w_edit.setProperty("is_barcode_input", False)

    # Non-QWidget (QWindow) synthetic Qt6 events must be ignored so keys aren't doubled
    ev_win = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_1, Qt.KeyboardModifier.NoModifier, "1")
    assert flt.eventFilter(win, ev_win) is False
    assert flt._buffer._chars == []

    # Rapid burst delivered via QWidget fires once
    for ch in "890123":
        ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_0, Qt.KeyboardModifier.NoModifier, ch)
        flt.eventFilter(w_edit, ev)
    enter_ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier)
    flt.eventFilter(w_edit, enter_ev)
    assert detected == ["890123"]
    win.destroy()
    app.processEvents()

    # CameraScannerWorker emits two distinct barcodes immediately (per-code cooldown), while deduping same code
    class _FakeBarcode:
        def __init__(self, text: str) -> None:
            self.text = text

    class _FakeCap:
        def __init__(self) -> None:
            self.calls = 0
            self.released = False

        def isOpened(self) -> bool:
            return True

        def set(self, *_args) -> bool:
            return True

        def read(self):
            self.calls += 1
            if self.calls <= 3:
                return True, b"frame"
            worker.stop()
            return False, None

        def release(self) -> None:
            self.released = True

    cap = _FakeCap()
    fake_cv2 = types.SimpleNamespace(
        CAP_DSHOW=700,
        CAP_PROP_FRAME_WIDTH=3,
        CAP_PROP_FRAME_HEIGHT=4,
        COLOR_BGR2RGB=4,
        VideoCapture=lambda *_a, **_kw: cap,
        cvtColor=lambda img, _code: None,
    )
    seq_results = [
        [_FakeBarcode("CAM-AAA")],
        [_FakeBarcode("CAM-AAA")],  # duplicate immediate -> cooldown suppresses
        [_FakeBarcode("CAM-BBB")],  # distinct code -> emitted immediately!
    ]
    idx = {"i": 0}

    def _fake_read(_frame):
        i = idx["i"]
        idx["i"] += 1
        return seq_results[i] if i < len(seq_results) else []

    fake_zxing = types.SimpleNamespace(read_barcodes=_fake_read)
    monkeypatch.setitem(sys.modules, "cv2", fake_cv2)
    monkeypatch.setitem(sys.modules, "zxingcpp", fake_zxing)
    if hasattr(barcode_service, "cv2"):
        monkeypatch.setattr(barcode_service, "cv2", fake_cv2)
    if hasattr(barcode_service, "zxingcpp"):
        monkeypatch.setattr(barcode_service, "zxingcpp", fake_zxing)

    worker = CameraScannerWorker(camera_index=0, cooldown_sec=2.0)
    emitted: list[tuple[str, str]] = []
    worker.barcode_scanned.connect(lambda c, s: emitted.append((c, s)))
    # Bypass cvtColor -> QImage conversion cleanly by patching QImage or frame array
    import numpy as np

    cap.read = lambda: (
        (True, np.zeros((10, 10, 3), dtype=np.uint8))
        if idx["i"] < 3
        else (worker.stop() or (False, None))
    )
    fake_cv2.cvtColor = lambda arr, _code: arr
    worker.run()
    assert cap.released is True
    assert [c for c, _ in emitted] == ["CAM-AAA", "CAM-BBB"]


def test_bw_html_zero_discount_omitted_and_thermal_multipage_pdf(
    tmp_path: Path,
) -> None:
    QApplication.instance() or QApplication([])
    items = [
        InvoiceItem(
            id=i + 1,
            invoice_id=1,
            part_id=i + 1,
            barcode=f"BC-{i}",
            part_number=f"PN-{i}",
            part_name=f"Spare Part Number {i}",
            quantity=1,
            unit_price=100.0,
            discount_percent=0.0,
            line_total=100.0,
            mrp=120.0,
        )
        for i in range(18)
    ]
    invoice = Invoice(
        id=1,
        invoice_number="SS-20261216-0001",
        customer_name="Walk-in Customer",
        items=items,
        subtotal=1800.0,
        discount_amount=0.0,
        tax_percent=0.0,
        tax_amount=0.0,
        grand_total=1800.0,
        payment_method="Cash",
        created_at="2026-12-16 12:00:00",
    )
    settings = {
        "store_name": "SS AUTO SPARE PARTS",
        "currency_symbol": "₹",
        "receipt_paper_size": "80mm",
        "receipt_show_actual_amount": "1",
    }
    html = build_receipt_html(invoice, settings)
    assert "Bill Discount:" not in html
    assert "#EFF6FF" not in html
    assert "#000000" in html or "#111111" in html

    pdf_out = tmp_path / "thermal_long.pdf"
    save_receipt_pdf(invoice, settings, pdf_out)
    assert pdf_out.is_file() and pdf_out.stat().st_size > 1500
