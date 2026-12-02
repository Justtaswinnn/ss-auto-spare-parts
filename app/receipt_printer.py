"""HTML invoice/receipt generation, A5 Portrait print dialog, and PDF export."""

from __future__ import annotations

import html
from pathlib import Path

from PySide6.QtCore import QMarginsF, QRectF, QSizeF
from PySide6.QtGui import QFont, QPageLayout, QPageSize, QPainter, QTextDocument
from PySide6.QtPrintSupport import QPrintPreviewDialog, QPrinter
from PySide6.QtWidgets import QWidget

from app.models import Invoice

# Logical width in ~96 DPI pixels matching A5 printable width (148mm - 16mm margins = 132mm)
_A5_LOGICAL_WIDTH = 500.0


def configure_a5_portrait_printer(printer: QPrinter) -> QPrinter:
    """Configure a QPrinter for A5 Portrait (148 x 210 mm) with 8 mm margins."""
    page_layout = QPageLayout(
        QPageSize(QPageSize.PageSizeId.A5),
        QPageLayout.Orientation.Portrait,
        QMarginsF(8.0, 8.0, 8.0, 8.0),
        QPageLayout.Unit.Millimeter,
    )
    printer.setPageLayout(page_layout)
    return printer


def build_receipt_html(invoice: Invoice, settings: dict[str, str]) -> str:
    """Generate clean A5-portrait printable HTML for a sales invoice."""
    store_name = html.escape(settings.get("store_name", "SS AUTO SPARE PARTS"))
    store_addr = html.escape(settings.get("store_address", ""))
    store_phone = html.escape(settings.get("store_phone", ""))
    store_gstin = html.escape(settings.get("store_gstin", ""))
    currency = html.escape(settings.get("currency_symbol", "₹"))
    footer = html.escape(settings.get("receipt_footer", "Thank you!"))

    rows_html = []
    for idx, item in enumerate(invoice.items, start=1):
        part_label = html.escape(item.part_name)
        meta_bits = [b for b in (item.part_number, item.barcode) if b]
        meta_html = (
            f"<br><span style='color:#6b7280;font-size:7.5pt;'>{html.escape(' | '.join(meta_bits))}</span>"
            if meta_bits
            else ""
        )
        rows_html.append(
            f"""
            <tr>
              <td width="5%" style="padding:5px 2px; border-bottom:1px solid #e5e7eb; vertical-align:top; white-space:nowrap;">{idx}</td>
              <td width="47%" style="padding:5px 4px; border-bottom:1px solid #e5e7eb; vertical-align:top;">{part_label}{meta_html}</td>
              <td width="8%" align="right" style="padding:5px 3px; border-bottom:1px solid #e5e7eb; vertical-align:top; white-space:nowrap;">{item.quantity}</td>
              <td width="14%" align="right" style="padding:5px 3px; border-bottom:1px solid #e5e7eb; vertical-align:top; white-space:nowrap;">{currency}{item.unit_price:.2f}</td>
              <td width="10%" align="right" style="padding:5px 3px; border-bottom:1px solid #e5e7eb; vertical-align:top; white-space:nowrap;">{item.discount_percent:.1f}%</td>
              <td width="16%" align="right" style="padding:5px 2px; border-bottom:1px solid #e5e7eb; vertical-align:top; white-space:nowrap;"><b>{currency}{item.line_total:.2f}</b></td>
            </tr>
            """
        )

    contact_parts = [
        p
        for p in (
            store_addr,
            f"Ph: {store_phone}" if store_phone else "",
            f"GSTIN: {store_gstin}" if store_gstin else "",
        )
        if p
    ]
    contact_line = " &nbsp;|&nbsp; ".join(contact_parts)

    return f"""
    <html>
    <body style="font-family:'Segoe UI', Arial, sans-serif; color:#111827; font-size:8.5pt; margin:0;">
      <div style="text-align:center; border-bottom:2px solid #1e3a5f; padding-bottom:6px; margin-bottom:8px;">
        <div style="font-size:13.5pt; font-weight:800; color:#111827; letter-spacing:0.4px;">{store_name}</div>
        <div style="color:#4b5563; font-size:7.5pt; margin-top:2px;">{contact_line}</div>
      </div>

      <table width="100%" style="margin-bottom:8px; font-size:8pt; border-collapse:collapse;">
        <tr>
          <td width="52%" valign="top" style="line-height:1.4;">
            <b>Invoice No:</b> {html.escape(invoice.invoice_number)}<br>
            <b>Date:</b> {html.escape(invoice.created_at)}<br>
            <b>Payment:</b> {html.escape(invoice.payment_method)}
          </td>
          <td width="48%" align="right" valign="top" style="line-height:1.4;">
            <b>Customer:</b> {html.escape(invoice.customer_name)}<br>
            <b>Phone:</b> {html.escape(invoice.customer_phone or '-')}<br>
            <b>Vehicle:</b> {html.escape(invoice.vehicle_info or '-')}
          </td>
        </tr>
      </table>

      <table width="100%" style="border-collapse:collapse; margin-bottom:10px; font-size:8pt;">
        <thead>
          <tr style="background:#f3f4f6; border-top:1px solid #d1d5db; border-bottom:1px solid #d1d5db;">
            <th width="5%" align="left" style="padding:5px 2px;">#</th>
            <th width="47%" align="left" style="padding:5px 4px;">Part / Item</th>
            <th width="8%" align="right" style="padding:5px 3px;">Qty</th>
            <th width="14%" align="right" style="padding:5px 3px;">Rate</th>
            <th width="10%" align="right" style="padding:5px 3px;">Disc</th>
            <th width="16%" align="right" style="padding:5px 2px;">Amount</th>
          </tr>
        </thead>
        <tbody>
          {''.join(rows_html)}
        </tbody>
      </table>

      <table width="100%" style="margin-top:6px; border-collapse:collapse;">
        <tr>
          <td width="40%" valign="top" style="color:#4b5563; font-size:7.5pt; padding-right:8px;">
            {f"<b>Notes:</b> {html.escape(invoice.notes)}" if invoice.notes else ""}
          </td>
          <td width="60%" valign="top">
            <table width="100%" style="font-size:8.5pt; border-collapse:collapse;">
              <tr>
                <td style="padding:2px 0; color:#4b5563; white-space:nowrap;">Subtotal:</td>
                <td align="right" style="padding:2px 0; white-space:nowrap;">{currency}{invoice.subtotal:.2f}</td>
              </tr>
              <tr>
                <td style="padding:2px 0; color:#4b5563; white-space:nowrap;">Discount:</td>
                <td align="right" style="padding:2px 0; white-space:nowrap;">-{currency}{invoice.discount_amount:.2f}</td>
              </tr>
              <tr>
                <td style="padding:2px 0; color:#4b5563; white-space:nowrap;">Tax ({invoice.tax_percent:.1f}%):</td>
                <td align="right" style="padding:2px 0; white-space:nowrap;">{currency}{invoice.tax_amount:.2f}</td>
              </tr>
              <tr style="font-size:10pt; font-weight:bold; color:#111827;">
                <td style="padding-top:5px; border-top:1.5px solid #111827; white-space:nowrap;">Grand Total:</td>
                <td align="right" style="padding-top:5px; border-top:1.5px solid #111827; white-space:nowrap;">{currency}{invoice.grand_total:.2f}</td>
              </tr>
            </table>
          </td>
        </tr>
      </table>

      <div style="text-align:center; margin-top:16px; padding-top:8px; border-top:1px dashed #9ca3af; color:#4b5563; font-size:7.5pt;">
        {footer}
      </div>
    </body>
    </html>
    """


def _build_receipt_document(invoice: Invoice, settings: dict[str, str]) -> QTextDocument:
    doc = QTextDocument()
    doc.setDefaultFont(QFont("Segoe UI", 9))
    doc.setHtml(build_receipt_html(invoice, settings))
    return doc


def _paint_document_a5(doc: QTextDocument, target: QPrinter) -> None:
    """Scale and paginate QTextDocument strictly within target's A5 printable rectangle."""
    configure_a5_portrait_printer(target)
    rect = target.pageLayout().paintRectPixels(target.resolution())
    if rect.width() <= 0 or rect.height() <= 0:
        return
    scale = rect.width() / _A5_LOGICAL_WIDTH
    logical_h = rect.height() / scale
    doc.setPageSize(QSizeF(_A5_LOGICAL_WIDTH, logical_h))

    painter = QPainter(target)
    try:
        total_pages = max(1, doc.pageCount())
        for page_idx in range(total_pages):
            if page_idx > 0:
                target.newPage()
            painter.save()
            painter.scale(scale, scale)
            clip = QRectF(0.0, page_idx * logical_h, _A5_LOGICAL_WIDTH, logical_h)
            painter.translate(0.0, -page_idx * logical_h)
            doc.drawContents(painter, clip)
            painter.restore()
    finally:
        painter.end()


def show_receipt_preview(parent: QWidget, invoice: Invoice, settings: dict[str, str]) -> None:
    """Open Qt A5 Portrait Print Preview dialog for an invoice."""
    printer = configure_a5_portrait_printer(QPrinter(QPrinter.PrinterMode.HighResolution))
    dialog = QPrintPreviewDialog(printer, parent)
    dialog.setWindowTitle(f"Receipt Preview (A5 Portrait) - {invoice.invoice_number}")
    dialog.resize(860, 660)
    # Prevent app-wide QComboBox/QLineEdit padding from squishing Qt's preview toolbar zoom box
    dialog.setStyleSheet(
        "QToolBar QComboBox, QToolBar QLineEdit, QToolBar QToolButton { min-height: 22px; padding: 1px 6px; }"
    )
    doc = _build_receipt_document(invoice, settings)
    dialog.paintRequested.connect(lambda target: _paint_document_a5(doc, target))
    dialog.exec()


def save_receipt_pdf(invoice: Invoice, settings: dict[str, str], pdf_path: Path | str) -> Path:
    """Export an invoice directly to an A5 Portrait PDF file."""
    path = Path(pdf_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    printer = configure_a5_portrait_printer(QPrinter(QPrinter.PrinterMode.HighResolution))
    printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
    printer.setOutputFileName(str(path))
    doc = _build_receipt_document(invoice, settings)
    _paint_document_a5(doc, printer)
    return path
