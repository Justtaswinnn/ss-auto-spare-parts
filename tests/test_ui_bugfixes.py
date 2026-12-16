"""Offscreen Qt UI regression tests covering modal scans, dialog sync, billing, settings, and badges."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QImage, QKeyEvent
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from app.database import DatabaseManager
from app.models import CartItem, Part
from app.ui.main_window import MainWindow
from app.ui.part_dialog import PartDialog
from app.ui.widgets import ConfirmDangerDialog
from app.updater import UpdateManifest


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_part_dialog_enter_advances_focus_and_preserves_synced_stock(
    tmp_path: Path,
) -> None:
    app = _app()
    db = DatabaseManager(tmp_path / "ui_part_dlg.db")
    pid = db.add_part(
        Part(
            barcode="SCAN-100",
            part_number="PN-100",
            name="Brake Shoe",
            cost_price=100.0,
            mrp=200.0,
            selling_price=180.0,
            quantity=5,
        )
    )
    part = db.get_part_by_id(pid)
    assert part is not None

    dlg = PartDialog(db, part=None)
    dlg.show()
    app.processEvents()
    dlg.barcode_edit.setFocus()
    dlg.barcode_edit.setText("NEW-SCAN-99")
    enter_ev = QKeyEvent(
        QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier
    )
    app.sendEvent(dlg.barcode_edit, enter_ev)
    app.processEvents()
    # Pressing Enter on barcode input moves focus instead of closing/submitting dialog
    assert dlg.isVisible() is True
    assert dlg.name_edit.hasFocus()
    dlg.close()

    # Edit existing part while stock changes in background (e.g. cloud sync)
    edit_dlg = PartDialog(db, part=part)
    db.adjust_stock(pid, 4, movement_type="IN", reference="SYNC")
    edit_dlg.sell_spin.setValue(175.0)
    edit_dlg._on_save()
    saved = db.get_part_by_id(pid)
    assert saved is not None
    assert saved.selling_price == pytest.approx(175.0)
    assert saved.quantity == 9


def test_settings_preserves_offline_printer_and_com_port_and_handles_backup_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _app()
    db = DatabaseManager(tmp_path / "ui_settings.db")
    db.update_settings(
        {
            "receipt_default_printer": "Missing Thermal Printer",
            "serial_port": "COM99",
        }
    )

    win = MainWindow(db)
    try:
        assert win.settings_tab.printer_combo.currentData() == "Missing Thermal Printer"
        assert "Offline" in win.settings_tab.printer_combo.currentText()
        assert win.settings_tab.serial_port_combo.currentData() == "COM99"
        assert "Disconnected" in win.settings_tab.serial_port_combo.currentText()

        errors: list[str] = []
        monkeypatch.setattr(
            db, "backup_database", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("Disk full"))
        )
        monkeypatch.setattr(
            QMessageBox,
            "critical",
            lambda _parent, _title, text: errors.append(text),
        )
        win.settings_tab._backup_db()
        assert errors and "Disk full" in errors[0]
    finally:
        win.close()


def test_main_window_modal_scan_guard_and_dirty_sync_protection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app()
    db = DatabaseManager(tmp_path / "ui_main.db")
    pid = db.add_part(
        Part(
            barcode="MW-100",
            part_number="PN-MW",
            name="Clutch Lever",
            cost_price=80.0,
            mrp=150.0,
            selling_price=120.0,
            quantity=6,
        )
    )

    win = MainWindow(db)
    try:
        # Non-PartDialog active modal blocks barcode scans from mutating background tabs
        blocking_dlg = QDialog(win)
        monkeypatch.setattr(QApplication, "activeModalWidget", lambda: blocking_dlg)
        win._switch_page(3)  # billing tab
        win._on_barcode_received("MW-100", "wedge")
        assert len(win.billing_tab.cart) == 0

        # Active dirty Settings edits & non-empty cart tax must not be overwritten by cloud sync
        win.billing_tab.add_part_by_id(pid)
        win.billing_tab.tax_spin.setValue(5.0)
        win.settings_tab.store_name_edit.setText("UNSAVED LOCAL NAME")
        assert win.settings_tab.has_unsaved_changes() is True

        db.update_settings({"store_name": "REMOTE SYNCED STORE", "tax_percent": "28.00"})
        win._on_cloud_sync_data_changed()
        assert win.settings_tab.store_name_edit.text() == "UNSAVED LOCAL NAME"
        assert win.billing_tab.tax_spin.value() == pytest.approx(5.0)

        # Updating part price in DB refreshes cart & ScanTab current part immediately
        p = db.get_part_by_id(pid)
        assert p is not None
        p.selling_price = 135.0
        p.quantity = 2
        db.update_part(p)
        win.billing_tab.sync_cart_with_db()
        assert win.billing_tab.cart[0].unit_price == pytest.approx(135.0)

        # Camera frames when _camera_running is False must be ignored cleanly
        win.scan_tab._camera_running = False
        win.scan_tab.update_camera_frame(QImage(10, 10, QImage.Format.Format_RGB32))

        # Send to bill from ScanTab by part ID works even without barcode
        no_bc_id = db.add_part(
            Part(barcode="", part_number="", name="Custom Gasket", selling_price=40.0, quantity=3)
        )
        no_bc = db.get_part_by_id(no_bc_id)
        assert no_bc is not None
        win.scan_tab._display_part(no_bc, "Lookup")
        win.scan_tab._send_current_to_bill()
        assert any(item.part_id == no_bc_id for item in win.billing_tab.cart)

        # Update available badge and skip clearing
        manifest = UpdateManifest(version="9.9.9", download_url="https://example.com/app.zip")
        win._on_update_available(manifest)
        updates_idx = win.stack.indexOf(win.updates_tab)
        assert win._nav_buttons[updates_idx][0].text() == "Updates (New)"
        win._on_banner_skip_clicked()
        assert win._nav_buttons[updates_idx][0].text() == "Updates"
        assert win._pending_update_manifest is None

        # Top sync button enables/disables on busy state and updates tooltip cleanly
        win.sync_tab._set_busy(True)
        assert win.top_sync_btn.isEnabled() is False
        win.sync_tab._set_busy(False)
        assert win.top_sync_btn.isEnabled() is True
    finally:
        win.close()
        app.processEvents()


def test_inventory_filter_preserves_checks_billing_discount_guard_and_danger_banner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _app()
    db = DatabaseManager(tmp_path / "ui_inv_bill.db")
    id_a = db.add_part(Part(barcode="FLT-1", name="Alpha Filter", selling_price=100.0, quantity=2))
    db.add_part(Part(barcode="FLT-2", name="Beta Belt", selling_price=200.0, quantity=5))

    win = MainWindow(db)
    try:
        # Check row 0 ("Alpha Filter"), filter to "Beta", then clear filter -> selection kept
        win.inventory_tab.table.item(0, 0).setCheckState(Qt.CheckState.Checked)
        assert id_a in win.inventory_tab._checked_part_ids
        win.inventory_tab.search_edit.setText("Beta")
        assert len(win.inventory_tab._parts_cache) == 1
        win.inventory_tab.search_edit.clear()
        checked_ids = {p.id for p in win.inventory_tab._checked_parts()}
        assert id_a in checked_ids

        # Discount > subtotal blocks checkout cleanly with warning
        win.billing_tab.add_part_by_id(id_a)
        win.billing_tab.discount_spin.setValue(500.0)
        warnings: list[str] = []
        monkeypatch.setattr(
            QMessageBox, "warning", lambda _p, _t, txt: warnings.append(txt)
        )
        win.billing_tab._checkout()
        assert warnings and "cannot exceed subtotal" in warnings[0]
        assert len(db.list_invoices()) == 0

        # ConfirmDangerDialog scopes CSS to #DangerBanner
        dlg = ConfirmDangerDialog(
            "Confirm",
            "Danger",
            "Details",
            "I confirm",
            parent=win,
        )
        danger_frame = dlg.findChild(object, "DangerBanner")
        assert danger_frame is not None
        assert "QFrame#DangerBanner" in danger_frame.styleSheet()
    finally:
        win.close()
