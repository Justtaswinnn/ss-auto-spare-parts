"""Tests for the rebuilt vector bill renderer, paper formats, PDF export, and preview UI."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QMarginsF
from PySide6.QtGui import QImage, QPageLayout, QPageSize, QPainter, QPdfWriter
from PySide6.QtPdf import QPdfDocument
from PySide6.QtPrintSupport import QPrinter, QPrinterInfo
from PySide6.QtWidgets import QApplication, QMessageBox
import pytest

from app.config import SYNCABLE_SETTINGS_KEYS
from app.database import DatabaseManager
from app.models import CartItem, Part
from app.receipt_printer import (
    AdvancedPrintDialog,
    ReceiptOptions,
    ReceiptPreviewDialog,
    _compute_discount_and_savings,
    amount_to_words,
    build_receipt_html,
    create_sample_test_invoice,
    direct_print_invoice,
    open_printer_preferences_ui,
    paint_receipt_to_device,
    render_receipt_preview_images,
    save_receipt_pdf,
)
from app.ui.billing_tab import BillingTab
from app.ui.inventory_tab import InventoryTab
from app.ui.main_window import MainWindow
from app.ui.part_dialog import PartDialog
from app.ui.print_tab import PrintTab
from app.ui.settings_tab import SettingsTab


def test_amount_to_words_indian_and_international() -> None:
    assert amount_to_words(0.0, "₹") == "Rupees Zero Only"
    assert amount_to_words(1652.0, "₹") == "Rupees One Thousand Six Hundred Fifty Two Only"
    assert (
        amount_to_words(125430.50, "₹")
        == "Rupees One Lakh Twenty Five Thousand Four Hundred Thirty and Fifty Paise Only"
    )
    assert (
        amount_to_words(2450.25, "$")
        == "Dollars Two Thousand Four Hundred Fifty and Twenty Five Cents Only"
    )


def test_receipt_html_includes_underline_actual_and_selling_amounts(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "bill_html.db")
    db.update_settings(
        {
            "store_name": "SS AUTO SPARE PARTS",
            "store_address": "14 Auto Market",
            "store_phone": "9876543210",
            "store_gstin": "29ABCDE1234F1Z5",
            "receipt_bill_title": "TAX INVOICE",
            "receipt_terms": "No return after 7 days.",
        }
    )
    pid = db.add_part(
        Part(
            barcode="89055511",
            part_number="BP-55",
            name="Brake Pad Set",
            cost_price=400.0,
            mrp=750.0,
            selling_price=650.0,
            quantity=10,
        )
    )
    invoice = db.create_invoice(
        [
            CartItem(
                part_id=pid,
                barcode="89055511",
                part_number="BP-55",
                name="Brake Pad Set",
                unit_price=650.0,
                quantity=2,
                max_available=10,
                discount_percent=10.0,
                cost_price=400.0,
                mrp=750.0,
            )
        ],
        customer_name="Kiran Motors",
        tax_percent=18.0,
        notes="Installed at counter",
    )
    settings = db.get_settings()

    html_both = build_receipt_html(invoice, settings)
    assert "<u>SS AUTO SPARE PARTS</u>" in html_both
    assert "TAX INVOICE" in html_both
    assert ">MRP</th>" in html_both
    assert "MRP (Total):" in html_both
    assert "Selling Amt" in html_both
    assert "1,500.00" in html_both
    assert "750.00" in html_both
    assert "1,170.00" in html_both
    # Total saved vs MRP = 1,500.00 - 1,170.00 = 330.00
    assert "You Saved:" in html_both
    assert "₹330.00" in html_both
    # Wholesale purchase cost must never be leaked on customer bills
    assert "400.00" not in html_both
    assert "Actual Amt" not in html_both
    assert "Actual Amount" not in html_both
    assert "Customer's Signature" not in html_both
    assert "Authorized Signatory" not in html_both
    assert "Signature" not in html_both
    assert "No return after 7 days." in html_both

    html_no_actual = build_receipt_html(
        invoice, settings, options=ReceiptOptions(show_actual_amount=False)
    )
    assert ">MRP</th>" not in html_no_actual
    assert "MRP (Total):" not in html_no_actual
    assert "Selling Amt" in html_no_actual
    assert "1,170.00" in html_no_actual

    html_no_title = build_receipt_html(
        invoice, settings, options=ReceiptOptions(show_bill_title=False)
    )
    assert "<u>SS AUTO SPARE PARTS</u>" in html_no_title
    assert "TAX INVOICE" not in html_no_title


def test_auto_discount_when_actual_higher_than_selling(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    assert app is not None

    db = DatabaseManager(tmp_path / "auto_disc.db")
    db.add_part(
        Part(
            barcode="AD-100",
            part_number="P-100",
            name="Headlamp Assembly",
            cost_price=550.0,
            mrp=1000.0,
            selling_price=800.0,
            quantity=5,
        )
    )

    billing = BillingTab(db)
    try:
        assert billing.add_barcode_to_cart("AD-100") is True
        # Auto-calculated 20.0% discount shown without double-discounting 800.00
        assert billing.cart[0].effective_discount_percent == pytest.approx(20.0)
        assert billing.cart[0].line_total == pytest.approx(800.0)
        assert "20.0%" in billing.cart_table.item(0, 2).text()
        assert billing.cart_table.item(0, 6).text() == "₹800.00"
        assert "-₹200.00 (20.0%)" in billing.auto_disc_lbl.text()

        inv = db.create_invoice(billing.cart, customer_name="Walk-in Customer", tax_percent=0.0)
        assert inv.actual_total == pytest.approx(1000.0)
        assert inv.subtotal == pytest.approx(800.0)
        assert inv.grand_total == pytest.approx(800.0)
        assert inv.items[0].effective_discount_percent == pytest.approx(20.0)
        # Dashboard profit is +250 (800 selling - 550 purchase cost), never minus -200!
        assert db.get_dashboard_summary()["today_profit"] == pytest.approx(250.0)

        html_out = build_receipt_html(inv, db.get_settings())
        assert "20.0%" in html_out
        assert "Discount (20.0%)" in html_out
        assert "-₹200.00" in html_out
        assert "You Saved:" in html_out
        assert "₹200.00" in html_out
        assert "550.00" not in html_out
        # Simple black & white palette check
        assert "#1e3a5f" not in html_out.lower()
        assert "#000000" in html_out.lower()
    finally:
        billing.close()
        app.processEvents()


def test_receipt_pdf_formats_and_multipage_pagination(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    assert app is not None

    db = DatabaseManager(tmp_path / "formats.db")
    cart: list[CartItem] = []
    for idx in range(1, 25):
        pid = db.add_part(
            Part(
                barcode=f"BC-{idx:04d}",
                part_number=f"PN-{idx:02d}",
                name=f"Auto Spare Component #{idx}",
                cost_price=100.0 + idx * 5,
                selling_price=160.0 + idx * 8,
                quantity=20,
            )
        )
        cart.append(
            CartItem(
                part_id=pid,
                barcode=f"BC-{idx:04d}",
                part_number=f"PN-{idx:02d}",
                name=f"Auto Spare Component #{idx}",
                unit_price=160.0 + idx * 8,
                quantity=2,
                max_available=20,
                cost_price=100.0 + idx * 5,
            )
        )
    invoice = db.create_invoice(cart, customer_name="Fleet Workshop", tax_percent=18.0)
    settings = db.get_settings()

    # A5 multi-page PDF (~420 x 595 pt)
    a5_pdf = save_receipt_pdf(invoice, settings, tmp_path / "bill_a5.pdf", paper_size="A5")
    pdf_doc = QPdfDocument()
    pdf_doc.load(str(a5_pdf))
    assert pdf_doc.pageCount() >= 2
    a5_size = pdf_doc.pagePointSize(0)
    assert 415 <= a5_size.width() <= 425
    assert 590 <= a5_size.height() <= 600
    pdf_doc.close()

    # A4 Portrait PDF (~595 x 842 pt)
    a4_pdf = save_receipt_pdf(invoice, settings, tmp_path / "bill_a4.pdf", paper_size="A4")
    pdf_doc.load(str(a4_pdf))
    assert pdf_doc.pageCount() >= 1
    a4_size = pdf_doc.pagePointSize(0)
    assert 590 <= a4_size.width() <= 600
    assert 836 <= a4_size.height() <= 848
    pdf_doc.close()

    # 80mm Thermal continuous roll PDF (~227 pt wide)
    th_pdf = save_receipt_pdf(
        invoice, settings, tmp_path / "bill_thermal.pdf", paper_size="THERMAL_80"
    )
    pdf_doc.load(str(th_pdf))
    assert pdf_doc.pageCount() == 1
    th_size = pdf_doc.pagePointSize(0)
    assert 222 <= th_size.width() <= 232
    assert th_size.height() > a5_size.height()
    pdf_doc.close()


def test_receipt_preview_dialog_and_billing_tab_actual_amount_offscreen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = QApplication.instance() or QApplication([])
    db = DatabaseManager(tmp_path / "ui_bill.db")
    pid = db.add_part(
        Part(
            barcode="UI-BILL-1",
            part_number="PN-77",
            name="Clutch Release Bearing",
            cost_price=300.0,
            mrp=600.0,
            selling_price=500.0,
            quantity=10,
        )
    )

    billing = BillingTab(db)
    try:
        assert billing.add_barcode_to_cart("UI-BILL-1") is True
        assert billing.cart_table.columnCount() == 7
        assert billing.cart_table.item(0, 2).text() == "₹600.00 (16.7%)"
        assert billing.cart_table.item(0, 6).text() == "₹500.00"
        assert billing.actual_total_lbl.text() == "₹600.00"
        assert billing.subtotal_lbl.text() == "₹500.00"
        assert billing.you_saved_lbl.text() == "₹100.00"

        # Increasing qty and discount updates MRP, Selling Total, and You Saved live
        assert billing.cart_table.horizontalHeaderItem(2).text() == "MRP"
        billing._on_qty_changed(0, 3)
        assert billing.cart_table.item(0, 2).text() == "₹1800.00 (16.7%)"
        assert billing.cart_table.item(0, 6).text() == "₹1500.00"
        assert billing.actual_total_lbl.text() == "₹1,800.00"
        assert billing.subtotal_lbl.text() == "₹1,500.00"
        assert billing.you_saved_lbl.text() == "₹300.00"
        billing.discount_spin.setValue(50.0)
        assert billing.you_saved_lbl.text() == "₹350.00"
        billing.discount_spin.setValue(0.0)
        assert billing.you_saved_lbl.text() == "₹300.00"

        inv = db.create_invoice(
            billing.cart,
            customer_name="Sri Ganesh Auto",
            tax_percent=18.0,
            notes="Verified part fit",
        )
        assert inv.actual_total == pytest.approx(1800.0)
        assert inv.items[0].mrp == pytest.approx(600.0)
        assert inv.items[0].cost_price == pytest.approx(300.0)
        assert db.get_dashboard_summary()["today_profit"] == pytest.approx(600.0)

        imgs = render_receipt_preview_images(inv, db.get_settings(), dpi=120)
        assert len(imgs) == 1
        assert imgs[0].width() > 300 and imgs[0].height() > 400

        saved_prefs: dict[str, str] = {}
        dlg = ReceiptPreviewDialog(
            inv,
            db.get_settings(),
            on_preferences_changed=lambda u: saved_prefs.update(u),
        )
        try:
            assert len(dlg._page_images) == 1
            assert not hasattr(dlg, "show_sig_cb")
            assert dlg.show_actual_cb.text() == "Show MRP"
            assert dlg.show_title_cb.isChecked() is True
            assert dlg.title_combo.isEnabled() is True

            dlg.show_title_cb.setChecked(False)
            assert dlg.title_combo.isEnabled() is False
            assert dlg.options.show_bill_title is False

            assert not hasattr(dlg, "show_sig_cb")
            assert dlg.show_actual_cb.text() == "Show MRP"
            dlg.show_actual_cb.setChecked(False)
            dlg.title_combo.setCurrentText("CASH MEMO")
            a4_idx = dlg.paper_combo.findData("A4")
            dlg.paper_combo.setCurrentIndex(a4_idx)
            assert dlg.options.paper_size == "A4"
            assert dlg.options.bill_title == "CASH MEMO"
            assert dlg.options.show_bill_title is False
            assert dlg.options.show_actual_amount is False
            dlg._persist_preferences()
            assert saved_prefs["receipt_paper_size"] == "A4"
            assert saved_prefs["receipt_bill_title"] == "CASH MEMO"
            assert saved_prefs["receipt_show_bill_title"] == "0"
            assert saved_prefs["receipt_show_actual_amount"] == "0"
        finally:
            dlg.close()

        # Also verify ReceiptOptions.from_settings honors receipt_show_bill_title="0" across all paper sizes
        db.update_settings({"receipt_show_bill_title": "0"})
        updated_settings = db.get_settings()
        assert ReceiptOptions.from_settings(updated_settings).show_bill_title is False
        for sz in ("A5", "A4", "THERMAL_80"):
            no_title_imgs = (
                render_receipt_preview_images(
                    inv,
                    updated_settings,
                    options=ReceiptOptions.from_settings(updated_settings),
                    dpi=100,
                )
                if sz == "A5"
                else render_receipt_preview_images(
                    inv,
                    updated_settings,
                    options=ReceiptOptions(paper_size=sz, show_bill_title=False),
                    dpi=100,
                )
            )
            assert len(no_title_imgs) >= 1

        # Verify PDF export preserves show_bill_title=False even when paper_size overrides options
        a4_no_title_pdf = save_receipt_pdf(
            inv,
            updated_settings,
            tmp_path / "bill_no_title.pdf",
            paper_size="A4",
            options=ReceiptOptions(show_bill_title=False, show_actual_amount=True),
        )
        assert a4_no_title_pdf.exists() and a4_no_title_pdf.stat().st_size > 1000

        # Verify SettingsTab loads and saves MRP and Bill Title visibility toggles cleanly
        monkeypatch.setattr(QMessageBox, "information", lambda *args, **kwargs: QMessageBox.StandardButton.Ok)
        settings_tab = SettingsTab(db)
        try:
            assert settings_tab.show_actual_cb.text() == "Show MRP alongside Selling Amount on bills"
            assert settings_tab.show_bill_title_cb.isChecked() is False
            assert settings_tab.bill_title_edit.isEnabled() is False
            settings_tab.show_bill_title_cb.setChecked(True)
            assert settings_tab.bill_title_edit.isEnabled() is True
            settings_tab.save_settings()
            assert db.get_setting("receipt_show_bill_title") == "1"
        finally:
            settings_tab.close()

        # Verify PartDialog validates Selling <= MRP and InventoryTab displays Buy Cost, MRP, Sell Price
        warnings_seen: list[str] = []
        monkeypatch.setattr(
            QMessageBox,
            "warning",
            lambda _parent, _title, text, *a, **k: (warnings_seen.append(text), QMessageBox.StandardButton.Ok)[1],
        )
        part_dlg = PartDialog(db)
        try:
            part_dlg.name_edit.setText("Clutch Disc")
            part_dlg.barcode_edit.setText("CD-900")
            part_dlg.cost_spin.setValue(450.0)
            part_dlg.mrp_spin.setValue(900.0)
            part_dlg.sell_spin.setValue(950.0)
            assert "cannot exceed MRP" in part_dlg.pricing_hint_lbl.text()
            part_dlg._on_save()
            assert len(warnings_seen) == 1
            assert part_dlg.saved_part_id is None

            part_dlg.sell_spin.setValue(750.0)
            assert "Profit/unit: ₹300.00" in part_dlg.pricing_hint_lbl.text()
            assert "16.7%" in part_dlg.pricing_hint_lbl.text()
            part_dlg._on_save()
            assert part_dlg.saved_part_id is not None
            saved_p = db.get_part_by_id(part_dlg.saved_part_id)
            assert saved_p is not None
            assert saved_p.cost_price == pytest.approx(450.0)
            assert saved_p.mrp == pytest.approx(900.0)
            assert saved_p.selling_price == pytest.approx(750.0)
        finally:
            part_dlg.close()

        inv_tab = InventoryTab(db)
        try:
            assert inv_tab.table.columnCount() == 13
            assert inv_tab.table.horizontalHeaderItem(8).text() == "Buy Cost"
            assert inv_tab.table.horizontalHeaderItem(9).text() == "MRP"
            assert inv_tab.table.horizontalHeaderItem(10).text() == "Sell Price"
        finally:
            inv_tab.close()
    finally:
        billing.close()
        app.processEvents()


def test_you_saved_section_across_discounts_and_formats(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    assert app is not None

    db = DatabaseManager(tmp_path / "you_saved.db")
    pid = db.add_part(
        Part(
            barcode="SAV-100",
            part_number="SV-100",
            name="Oil Filter Premium",
            cost_price=220.0,
            mrp=500.0,
            selling_price=425.0,
            quantity=10,
        )
    )
    inv_both_disc = db.create_invoice(
        [
            CartItem(
                part_id=pid,
                barcode="SAV-100",
                part_number="SV-100",
                name="Oil Filter Premium",
                unit_price=425.0,
                quantity=2,
                max_available=10,
                cost_price=220.0,
                mrp=500.0,
            )
        ],
        customer_name="Ramesh Garage",
        overall_discount_amount=50.0,
        tax_percent=18.0,
    )
    settings = db.get_settings()

    # MRP = 1,000, Selling Subtotal = 850 (auto diff = 150) + Bill Discount = 50 -> total_saved = 200
    auto_diff, auto_pct, saved_with_mrp = _compute_discount_and_savings(
        inv_both_disc, include_mrp=True
    )
    assert auto_diff == pytest.approx(150.0)
    assert auto_pct == pytest.approx(15.0)
    assert saved_with_mrp == pytest.approx(200.0)

    html_saved = build_receipt_html(inv_both_disc, settings)
    assert "You Saved:" in html_saved
    assert "₹200.00" in html_saved

    # When MRP is hidden on the bill, savings reflects visible bill discount only (₹50.00)
    _, _, saved_no_mrp = _compute_discount_and_savings(inv_both_disc, include_mrp=False)
    assert saved_no_mrp == pytest.approx(50.0)
    html_hidden_mrp = build_receipt_html(
        inv_both_disc, settings, options=ReceiptOptions(show_actual_amount=False)
    )
    assert "You Saved:" in html_hidden_mrp
    assert "₹50.00" in html_hidden_mrp

    # Render A5, A4, and 80mm Thermal cleanly with the You Saved section
    for sz in ("A5", "A4", "THERMAL_80"):
        pdf_path = save_receipt_pdf(
            inv_both_disc,
            settings,
            tmp_path / f"saved_{sz.lower()}.pdf",
            paper_size=sz,
        )
        assert pdf_path.exists() and pdf_path.stat().st_size > 1000
        imgs = render_receipt_preview_images(
            inv_both_disc,
            settings,
            options=ReceiptOptions(paper_size=sz),
            dpi=120,
        )
        assert len(imgs) >= 1

    # When selling at full MRP with zero discounts, You Saved section is hidden
    pid_full = db.add_part(
        Part(
            barcode="FULL-100",
            part_number="FL-100",
            name="Spark Plug",
            cost_price=80.0,
            mrp=150.0,
            selling_price=150.0,
            quantity=10,
        )
    )
    inv_no_disc = db.create_invoice(
        [
            CartItem(
                part_id=pid_full,
                barcode="FULL-100",
                part_number="FL-100",
                name="Spark Plug",
                unit_price=150.0,
                quantity=1,
                max_available=10,
                cost_price=80.0,
                mrp=150.0,
            )
        ],
        customer_name="Walk-in Customer",
        tax_percent=0.0,
    )
    _, _, zero_saved = _compute_discount_and_savings(inv_no_disc, include_mrp=True)
    assert zero_saved == 0.0
    html_zero = build_receipt_html(inv_no_disc, settings)
    assert "You Saved:" not in html_zero


def _find_ink_bounds(img: QImage, dark_only: bool = False) -> tuple[int, int, int, int]:
    """Return (min_x, min_y, max_x, max_y) of painted pixels in a rendered page QImage."""
    w, h = img.width(), img.height()
    min_x, min_y = w, h
    max_x, max_y = -1, -1
    thresh = 120 if dark_only else 245
    for y in range(0, h, 2):
        for x in range(0, w, 2):
            c = img.pixelColor(x, y)
            if c.alpha() > 10 and (c.red() < thresh or c.green() < thresh or c.blue() < thresh):
                if x < min_x:
                    min_x = x
                if x > max_x:
                    max_x = x
                if y < min_y:
                    min_y = y
                if y > max_y:
                    max_y = y
    return min_x, min_y, max_x, max_y


def test_a5_on_a4_keeps_a5_bounds_and_thank_you_directly_below_boxes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = QApplication.instance() or QApplication([])
    assert app is not None

    db = DatabaseManager(tmp_path / "a5_on_a4.db")
    pid = db.add_part(
        Part(
            barcode="A5A4-1",
            part_number="PN-A5",
            name="Oil Filter Element",
            cost_price=120.0,
            mrp=250.0,
            selling_price=200.0,
            quantity=10,
        )
    )
    inv = db.create_invoice(
        [
            CartItem(
                part_id=pid,
                barcode="A5A4-1",
                part_number="PN-A5",
                name="Oil Filter Element",
                unit_price=200.0,
                quantity=2,
                max_available=10,
                cost_price=120.0,
                mrp=250.0,
            )
        ],
        customer_name="Walk-in Customer",
        tax_percent=18.0,
    )
    settings = db.get_settings()
    assert settings.get("receipt_paper_size") == "A5"
    assert settings.get("receipt_a5_on_a4") == "1"

    # Default settings with A5 + receipt_a5_on_a4=1 outputs an A4 sheet (595 x 842 pt)
    # where the bill content strictly stays within top-left A5 (148 x 210 mm), leaving
    # the right strip (>152 mm) and bottom strip (>214 mm) completely blank.
    a4_carrier_pdf = save_receipt_pdf(inv, settings, tmp_path / "bill_default_a5_on_a4.pdf")
    pdf_doc = QPdfDocument()
    pdf_doc.load(str(a4_carrier_pdf))
    assert pdf_doc.pageCount() == 1
    pt_size = pdf_doc.pagePointSize(0)
    assert 590 <= pt_size.width() <= 600
    assert 836 <= pt_size.height() <= 848
    rendered_pdf_img = pdf_doc.render(0, pt_size.toSize() * 2)
    pdf_doc.close()

    _min_x, _min_y, max_x, max_y = _find_ink_bounds(rendered_pdf_img)
    _d0, _d1, dark_max_x, dark_max_y = _find_ink_bounds(rendered_pdf_img, dark_only=True)
    px_per_mm_pdf = rendered_pdf_img.width() / 210.0
    assert max_x <= int(round(152.0 * px_per_mm_pdf))
    assert max_y <= int(round(214.0 * px_per_mm_pdf))
    assert dark_max_x <= int(round(145.0 * px_per_mm_pdf))
    # Short 1-item bill + thank-you footer just below the boxes ends well above the A5 bottom (210 mm)
    assert dark_max_y <= int(round(155.0 * px_per_mm_pdf))

    # Even in cut-sheet A5 preview (a5_on_a4=False), thank-you footer sits just below the summary boxes
    # instead of pinned at the bottom margin (203 mm)
    a5_imgs = render_receipt_preview_images(
        inv,
        settings,
        options=ReceiptOptions(paper_size="A5", a5_on_a4=False),
        dpi=150,
    )
    assert len(a5_imgs) == 1
    _ax0, _ay0, _ax1, a5_max_y = _find_ink_bounds(a5_imgs[0])
    a5_px_per_mm = a5_imgs[0].width() / 148.0
    assert a5_max_y <= int(round(155.0 * a5_px_per_mm))

    # Rendering via QPrinter locked to A4 with preserve_printer_layout=True never stretches A5 to full A4
    a4_printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    forced_a4_pdf = tmp_path / "forced_a4_printer.pdf"
    a4_printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
    a4_printer.setOutputFileName(str(forced_a4_pdf))
    a4_printer.setPageLayout(
        QPageLayout(
            QPageSize(QPageSize.PageSizeId.A4),
            QPageLayout.Orientation.Portrait,
            QMarginsF(10, 10, 10, 10),
            QPageLayout.Unit.Millimeter,
        )
    )
    pages_printed = paint_receipt_to_device(
        a4_printer,
        inv,
        settings,
        options=ReceiptOptions(paper_size="A5", a5_on_a4=False),
        preserve_printer_layout=True,
    )
    assert pages_printed == 1
    pdf_doc.load(str(forced_a4_pdf))
    assert pdf_doc.pageCount() == 1
    p_size = pdf_doc.pagePointSize(0)
    assert 590 <= p_size.width() <= 600
    printer_img = pdf_doc.render(0, p_size.toSize() * 2)
    pdf_doc.close()
    _px0, _py0, p_max_x, p_max_y = _find_ink_bounds(printer_img)
    _dp0, _dp1, dp_max_x, dp_max_y = _find_ink_bounds(printer_img, dark_only=True)
    px_per_mm_pr = printer_img.width() / 210.0
    assert p_max_x <= int(round(155.0 * px_per_mm_pr))
    assert p_max_y <= int(round(218.0 * px_per_mm_pr))
    assert dp_max_x <= int(round(148.0 * px_per_mm_pr))
    assert dp_max_y <= int(round(160.0 * px_per_mm_pr))

    # Preview & Settings UI expose and persist receipt_a5_on_a4
    saved_prefs: dict[str, str] = {}
    dlg = ReceiptPreviewDialog(inv, settings, on_preferences_changed=lambda u: saved_prefs.update(u))
    try:
        assert dlg.a5_on_a4_cb.isChecked() is True
        assert dlg.a5_on_a4_cb.isEnabled() is True
        dlg.a5_on_a4_cb.setChecked(False)
        assert dlg.options.a5_on_a4 is False
        dlg._persist_preferences()
        assert saved_prefs["receipt_a5_on_a4"] == "0"
        a4_idx = dlg.paper_combo.findData("A4")
        dlg.paper_combo.setCurrentIndex(a4_idx)
        assert dlg.a5_on_a4_cb.isEnabled() is False
    finally:
        dlg.close()
        dlg.deleteLater()
        app.processEvents()

    monkeypatch.setattr(QMessageBox, "information", lambda *args, **kwargs: QMessageBox.StandardButton.Ok)
    st = SettingsTab(db)
    try:
        assert st.a5_on_a4_cb.isChecked() is True
        assert st.a5_on_a4_cb.isEnabled() is True
        st.a5_on_a4_cb.setChecked(False)
        st.save_settings()
        assert db.get_setting("receipt_a5_on_a4") == "0"
        st.paper_size_combo.setCurrentIndex(st.paper_size_combo.findData("A4"))
        assert st.a5_on_a4_cb.isEnabled() is False
    finally:
        st.close()
        st.deleteLater()
        app.processEvents()

    # Both receipt_default_printer and receipt_a5_on_a4 stay per-PC across cloud sync
    assert "receipt_default_printer" not in SYNCABLE_SETTINGS_KEYS
    assert "receipt_a5_on_a4" not in SYNCABLE_SETTINGS_KEYS

    # If a DB backup from an Epson PC lists EPSON while this PC has Canon G670 as default,
    # ReceiptPreviewDialog selects this PC's default printer rather than index 0 (Fax/XPS).
    class _FakePrinterInfo:
        def __init__(self, name: str) -> None:
            self._name = name

        def printerName(self) -> str:
            return self._name

    monkeypatch.setattr(
        QPrinterInfo,
        "availablePrinters",
        staticmethod(lambda: [_FakePrinterInfo("Fax"), _FakePrinterInfo("Canon G670")]),
    )
    monkeypatch.setattr(QPrinterInfo, "defaultPrinterName", staticmethod(lambda: "Canon G670"))
    other_pc_settings = dict(settings)
    other_pc_settings["receipt_default_printer"] = "EPSON L3150 Series"
    canon_dlg = ReceiptPreviewDialog(inv, other_pc_settings)
    try:
        assert canon_dlg.printer_combo.currentData() == "Canon G670"
    finally:
        canon_dlg.close()
        canon_dlg.deleteLater()
        app.processEvents()


def test_dedicated_print_center_and_checkout_auto_print(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = QApplication.instance() or QApplication([])
    assert app is not None

    db = DatabaseManager(tmp_path / "print_center.db")
    db.add_part(
        Part(
            barcode="PC-101",
            part_number="P-101",
            name="Timing Belt Kit",
            cost_price=600.0,
            mrp=1100.0,
            selling_price=950.0,
            quantity=15,
        )
    )

    monkeypatch.setattr(
        QMessageBox,
        "information",
        lambda *args, **kwargs: QMessageBox.StandardButton.Ok,
    )

    win = MainWindow(db)
    try:
        assert win.page_count == 8
        assert win.print_tab is not None
        assert win.stack.indexOf(win.print_tab) == 4
        assert len(win.print_tab._preview_images) == 1
        assert "Sample Test Bill" in win.print_tab.preview_source_lbl.text()

        # Configure per-PC print rules in Print Center: A5-on-A4, 2 copies, instant direct print
        win.print_tab.a5_on_a4_cb.setChecked(True)
        win.print_tab.copies_spin.setValue(2)
        direct_idx = win.print_tab.checkout_mode_combo.findData("direct")
        assert direct_idx >= 0
        win.print_tab.checkout_mode_combo.setCurrentIndex(direct_idx)
        win.print_tab.save_settings()

        assert db.get_setting("receipt_auto_print_mode") == "direct"
        assert db.get_setting("receipt_default_copies") == "2"
        assert db.get_setting("receipt_a5_on_a4") == "1"

        # Checkout in BillingTab triggers direct_print_invoice automatically without preview modal
        printed_calls: list[tuple[str, int]] = []
        monkeypatch.setattr(
            "app.ui.billing_tab.direct_print_invoice",
            lambda inv, cfg, **kw: (
                printed_calls.append((inv.invoice_number, int(kw.get("copies") or 1))),
                ("Canon G670", 1),
            )[1],
        )
        assert win.billing_tab.add_barcode_to_cart("PC-101") is True
        win.billing_tab._checkout()
        assert len(printed_calls) == 1
        created_inv_no, used_copies = printed_calls[0]
        assert used_copies == 2

        # Billing checkout automatically updated Print Center's Quick Reprint table
        assert win.print_tab.inv_table.rowCount() == 1
        assert win.print_tab.inv_table.item(0, 0).text() == created_inv_no

        # Selecting the invoice switches Live Preview from Sample Test Bill to the real bill
        win.print_tab.inv_table.selectRow(0)
        assert created_inv_no in win.print_tab.preview_source_lbl.text()
        assert win.print_tab.reset_sample_btn.isHidden() is False

        # Clicking Test Print uses direct_print_invoice with the sample bill
        pt_calls: list[tuple[str, int]] = []
        monkeypatch.setattr(
            "app.ui.print_tab.direct_print_invoice",
            lambda inv, cfg, **kw: (
                pt_calls.append((inv.invoice_number, int(kw.get("copies") or 1))),
                ("EPSON L3150 Series", 1),
            )[1],
        )
        win.print_tab._on_test_print()
        assert pt_calls == [("TEST-0001", 2)]

        win.print_tab._on_direct_print_selected()
        assert pt_calls[-1] == (created_inv_no, 2)

        # Verify real error when no Windows printer is present
        monkeypatch.setattr(QPrinterInfo, "availablePrinters", staticmethod(lambda: []))
        sample = create_sample_test_invoice(db.get_settings())
        with pytest.raises(RuntimeError, match="No Windows printer"):
            direct_print_invoice(sample, db.get_settings())

        # Mode "none" saves sale without opening preview or calling direct print
        db.update_settings({"receipt_auto_print_mode": "none"})
        assert win.billing_tab.add_barcode_to_cart("PC-101") is True
        win.billing_tab._checkout()
        assert len(printed_calls) == 1
        assert win.print_tab.inv_table.rowCount() == 2
    finally:
        win.close()
        win.deleteLater()
        app.processEvents()


def test_advanced_print_dialog_live_preview_and_page_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = QApplication.instance() or QApplication([])
    assert app is not None

    db = DatabaseManager(tmp_path / "adv_print.db")
    cart: list[CartItem] = []
    for idx in range(1, 25):
        pid = db.add_part(
            Part(
                barcode=f"ADV-{idx:04d}",
                part_number=f"AP-{idx:02d}",
                name=f"Engine Gasket Component #{idx}",
                cost_price=90.0 + idx,
                selling_price=150.0 + idx * 2,
                quantity=10,
            )
        )
        cart.append(
            CartItem(
                part_id=pid,
                barcode=f"ADV-{idx:04d}",
                part_number=f"AP-{idx:02d}",
                name=f"Engine Gasket Component #{idx}",
                unit_price=150.0 + idx * 2,
                quantity=1,
                max_available=10,
                cost_price=90.0 + idx,
            )
        )
    inv = db.create_invoice(cart, customer_name="Workshop One", tax_percent=18.0)
    settings = db.get_settings()

    class _FakePrinter:
        def __init__(self, name: str) -> None:
            self._name = name

        def printerName(self) -> str:
            return self._name

    printers = [_FakePrinter("EPSON L3150 Series"), _FakePrinter("Canon G670")]
    dlg = AdvancedPrintDialog(
        invoice=inv,
        settings=settings,
        options=ReceiptOptions.from_settings(settings),
        printers=printers,  # type: ignore[arg-type]
        selected_printer_name="Canon G670",
        copies=2,
    )
    try:
        assert dlg.printer_combo.currentData() == "Canon G670"
        assert dlg.copies_spin.value() == 2
        assert len(dlg._page_images) >= 2
        assert dlg.preview_img_lbl.pixmap() is not None
        assert dlg.preview_img_lbl.pixmap().isNull() is False
        assert "Page 1 of" in dlg.preview_page_lbl.text()
        assert dlg.selected_page_range() is None

        # Step preview to page 2
        dlg.next_page_btn.click()
        assert "Page 2 of" in dlg.preview_page_lbl.text()

        # Enable custom page range (2 to 2)
        dlg.range_pages_radio.setChecked(True)
        assert dlg.from_page_spin.isEnabled() is True
        dlg.from_page_spin.setValue(2)
        dlg.to_page_spin.setValue(2)
        assert dlg.selected_page_range() == (2, 2)
    finally:
        dlg.close()
        dlg.deleteLater()
        app.processEvents()

    # Verify page_range=(2, 2) renders strictly 1 page onto QPdfWriter
    range_pdf = tmp_path / "page_2_only.pdf"
    writer = QPdfWriter(str(range_pdf))
    printed_pages = paint_receipt_to_device(
        writer,
        inv,
        settings,
        ReceiptOptions.from_settings(settings),
        page_range=(2, 2),
    )
    assert printed_pages == 1
    pdf_doc = QPdfDocument()
    pdf_doc.load(str(range_pdf))
    try:
        assert pdf_doc.pageCount() == 1
    finally:
        pdf_doc.close()

    # open_printer_preferences_ui refuses unvalidated printer names safely
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **kw: QMessageBox.StandardButton.Ok)
    assert open_printer_preferences_ui("Evil && Inject.exe", printers=printers) is False  # type: ignore[arg-type]
