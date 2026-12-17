"""Tests for CSV/XLSX import/export and receipt HTML/PDF generation."""

from pathlib import Path
from PySide6.QtPdf import QPdfDocument
from PySide6.QtWidgets import QApplication

from app.database import DatabaseManager
from app.import_export import export_parts_csv, export_parts_xlsx, import_parts_from_file
from app.models import CartItem, Part
from app.receipt_printer import build_receipt_html, save_receipt_pdf


def test_csv_and_xlsx_roundtrip(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "source.db")
    db.add_part(
        Part(
            barcode="99001122",
            part_number="AF-10",
            name="Air Filter",
            category="Filters",
            brand="Denso",
            vehicle_compatibility="i20",
            rack_location="B-2",
            cost_price=250.0,
            mrp=450.0,
            selling_price=400.0,
            quantity=15,
            min_stock=4,
        )
    )
    parts = db.list_parts()

    csv_path = tmp_path / "parts.csv"
    xlsx_path = tmp_path / "parts.xlsx"
    assert export_parts_csv(parts, csv_path) == 1
    assert export_parts_xlsx(parts, xlsx_path) == 1

    db2 = DatabaseManager(tmp_path / "target.db")
    res_add = import_parts_from_file(db2, csv_path)
    assert res_add == {"added": 1, "updated": 0, "skipped": 0}

    res_upd = import_parts_from_file(db2, xlsx_path)
    assert res_upd == {"added": 0, "updated": 1, "skipped": 0}

    imported = db2.get_part_by_barcode("99001122")
    assert imported is not None
    assert imported.name == "Air Filter"
    assert imported.rack_location == "B-2"
    assert imported.cost_price == 250.0
    assert imported.mrp == 450.0
    assert imported.selling_price == 400.0


def test_receipt_html_and_pdf(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    assert app is not None

    db = DatabaseManager(tmp_path / "receipt.db")
    pid = db.add_part(
        Part(barcode="5550001", name="Clutch Plate", selling_price=1500.0, quantity=4)
    )
    invoice = db.create_invoice(
        [CartItem(part_id=pid, barcode="5550001", part_number="", name="Clutch Plate", unit_price=1500.0, quantity=1, max_available=4)],
        customer_name="Amit Garage",
        tax_percent=18.0,
    )
    settings = db.get_settings()
    html_out = build_receipt_html(invoice, settings)
    assert "SS AUTO SPARE PARTS" in html_out
    assert "Clutch Plate" in html_out
    assert invoice.invoice_number in html_out

    pdf_path = save_receipt_pdf(invoice, settings, tmp_path / "inv.pdf")
    assert pdf_path.exists()
    assert pdf_path.stat().st_size > 1000

    # Default settings (A5 with receipt_a5_on_a4=1) uses an A4 carrier sheet (~595 x 842 pt)
    # so printing on A4 paper never stretches the A5 bill across the whole sheet
    pdf_doc = QPdfDocument()
    pdf_doc.load(str(pdf_path))
    try:
        assert pdf_doc.pageCount() >= 1
        page_pt = pdf_doc.pagePointSize(0)
        assert page_pt.width() < page_pt.height()
        assert 590 <= page_pt.width() <= 600
        assert 836 <= page_pt.height() <= 848
    finally:
        pdf_doc.close()

    # Cut-sheet A5 mode (receipt_a5_on_a4="0" / explicit paper_size="A5") produces ~420 x 595 pt
    cut_a5_pdf = save_receipt_pdf(invoice, settings, tmp_path / "inv_cut_a5.pdf", paper_size="A5")
    pdf_doc.load(str(cut_a5_pdf))
    try:
        assert pdf_doc.pageCount() >= 1
        cut_pt = pdf_doc.pagePointSize(0)
        assert cut_pt.width() < cut_pt.height()
        assert 415 <= cut_pt.width() <= 425
        assert 590 <= cut_pt.height() <= 600
    finally:
        pdf_doc.close()
