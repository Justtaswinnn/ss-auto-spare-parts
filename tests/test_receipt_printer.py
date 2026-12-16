"""Tests for the rebuilt vector bill renderer, paper formats, PDF export, and preview UI."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtPdf import QPdfDocument
from PySide6.QtWidgets import QApplication
import pytest

from app.database import DatabaseManager
from app.models import CartItem, Part
from app.receipt_printer import (
    ReceiptOptions,
    ReceiptPreviewDialog,
    amount_to_words,
    build_receipt_html,
    render_receipt_preview_images,
    save_receipt_pdf,
)
from app.ui.billing_tab import BillingTab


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
    assert "Actual Amt" in html_both
    assert "Selling Amt" in html_both
    assert "800.00" in html_both
    assert "400.00" in html_both
    assert "1,170.00" in html_both
    assert "Customer's Signature" in html_both
    assert "Authorized Signatory" in html_both
    assert "No return after 7 days." in html_both

    html_no_actual = build_receipt_html(
        invoice, settings, options=ReceiptOptions(show_actual_amount=False)
    )
    assert "Actual Amt" not in html_no_actual
    assert "Selling Amt" in html_no_actual
    assert "1,170.00" in html_no_actual


def test_auto_discount_when_actual_higher_than_selling(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    assert app is not None

    db = DatabaseManager(tmp_path / "auto_disc.db")
    db.add_part(
        Part(
            barcode="AD-100",
            part_number="P-100",
            name="Headlamp Assembly",
            cost_price=1000.0,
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

        html_out = build_receipt_html(inv, db.get_settings())
        assert "20.0%" in html_out
        assert "Discount (20.0%)" in html_out
        assert "-₹200.00" in html_out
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
    tmp_path: Path,
) -> None:
    app = QApplication.instance() or QApplication([])
    db = DatabaseManager(tmp_path / "ui_bill.db")
    pid = db.add_part(
        Part(
            barcode="UI-BILL-1",
            part_number="PN-77",
            name="Clutch Release Bearing",
            cost_price=300.0,
            selling_price=500.0,
            quantity=10,
        )
    )

    billing = BillingTab(db)
    try:
        assert billing.add_barcode_to_cart("UI-BILL-1") is True
        assert billing.cart_table.columnCount() == 7
        assert billing.cart_table.item(0, 2).text() == "₹300.00"
        assert billing.cart_table.item(0, 6).text() == "₹500.00"
        assert billing.actual_total_lbl.text() == "₹300.00"
        assert billing.subtotal_lbl.text() == "₹500.00"

        # Increasing qty updates both Actual Amount and Selling Total live
        billing._on_qty_changed(0, 3)
        assert billing.cart_table.item(0, 2).text() == "₹900.00"
        assert billing.cart_table.item(0, 6).text() == "₹1500.00"
        assert billing.actual_total_lbl.text() == "₹900.00"
        assert billing.subtotal_lbl.text() == "₹1,500.00"

        inv = db.create_invoice(
            billing.cart,
            customer_name="Sri Ganesh Auto",
            tax_percent=18.0,
            notes="Verified part fit",
        )
        assert inv.actual_total == pytest.approx(900.0)
        assert inv.items[0].cost_price == pytest.approx(300.0)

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
            dlg.show_actual_cb.setChecked(False)
            dlg.title_combo.setCurrentText("CASH MEMO")
            a4_idx = dlg.paper_combo.findData("A4")
            dlg.paper_combo.setCurrentIndex(a4_idx)
            assert dlg.options.paper_size == "A4"
            assert dlg.options.bill_title == "CASH MEMO"
            assert dlg.options.show_actual_amount is False
            dlg._persist_preferences()
            assert saved_prefs["receipt_paper_size"] == "A4"
            assert saved_prefs["receipt_bill_title"] == "CASH MEMO"
            assert saved_prefs["receipt_show_actual_amount"] == "0"
        finally:
            dlg.close()
    finally:
        billing.close()
        app.processEvents()
