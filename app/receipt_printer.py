"""Vector receipt/bill renderer, PDF exporter (QPdfWriter), and standalone Print Preview dialog."""

from __future__ import annotations

from dataclasses import dataclass
import html
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Callable
import uuid

from PySide6.QtCore import QMarginsF, QPointF, QRectF, QSizeF, Qt, QUrl
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QFont,
    QFontMetricsF,
    QImage,
    QKeySequence,
    QPageLayout,
    QPageSize,
    QPainter,
    QPaintDevice,
    QPdfWriter,
    QPen,
    QPixmap,
    QShortcut,
    QTextDocument,
)
from PySide6.QtPrintSupport import QPrinter, QPrinterInfo
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from app.config import EXPORTS_DIR
from app.models import Invoice, InvoiceItem

# Logical width kept for backward compatibility with _paint_document_a5
_A5_LOGICAL_WIDTH = 500.0

_INK_DARK = QColor("#000000")
_INK_MUTED = QColor("#333333")
_INK_FAINT = QColor("#555555")
_NAVY = QColor("#000000")
_BORDER = QColor("#000000")
_BORDER_LIGHT = QColor("#999999")
_BG_HEADER = QColor("#FFFFFF")
_BG_TINT = QColor("#FFFFFF")
_BG_TOTAL = QColor("#FFFFFF")
_BG_GRAND = QColor("#FFFFFF")
_GREEN_DARK = QColor("#000000")
_WHITE = QColor("#FFFFFF")


@dataclass(frozen=True)
class PaperFormat:
    """Physical page geometry and logical coordinate width for a bill paper size."""

    key: str
    label: str
    page_size_id: QPageSize.PageSizeId | None
    width_mm: float
    height_mm: float
    margin_mm: float
    logical_width: float

    @property
    def printable_width_mm(self) -> float:
        return max(10.0, self.width_mm - 2.0 * self.margin_mm)

    @property
    def printable_height_mm(self) -> float:
        return max(20.0, self.height_mm - 2.0 * self.margin_mm)

    @property
    def default_logical_height(self) -> float:
        return self.logical_width * (self.printable_height_mm / self.printable_width_mm)


PAPER_FORMATS: dict[str, PaperFormat] = {
    "A5": PaperFormat(
        key="A5",
        label="A5 Portrait (148 x 210 mm)",
        page_size_id=QPageSize.PageSizeId.A5,
        width_mm=148.0,
        height_mm=210.0,
        margin_mm=7.0,
        logical_width=520.0,
    ),
    "A4": PaperFormat(
        key="A4",
        label="A4 Portrait (210 x 297 mm)",
        page_size_id=QPageSize.PageSizeId.A4,
        width_mm=210.0,
        height_mm=297.0,
        margin_mm=10.0,
        logical_width=680.0,
    ),
    "THERMAL_80": PaperFormat(
        key="THERMAL_80",
        label="Thermal Roll (80 mm)",
        page_size_id=None,
        width_mm=80.0,
        height_mm=297.0,
        margin_mm=3.5,
        logical_width=290.0,
    ),
}


@dataclass
class ReceiptOptions:
    """User-configurable formatting options for rendering and printing a bill."""

    paper_size: str = "A5"
    bill_title: str = "TAX INVOICE"
    show_bill_title: bool = True
    show_actual_amount: bool = True
    show_terms: bool = True
    a5_on_a4: bool = False

    @classmethod
    def from_settings(cls, settings: dict[str, str]) -> ReceiptOptions:
        raw_paper = (settings.get("receipt_paper_size") or "A5").strip().upper()
        paper = raw_paper if raw_paper in PAPER_FORMATS else "A5"
        title = (settings.get("receipt_bill_title") or "TAX INVOICE").strip() or "TAX INVOICE"
        show_bill_title = str(settings.get("receipt_show_bill_title", "1")).strip() != "0"
        show_actual = str(settings.get("receipt_show_actual_amount", "1")).strip() != "0"
        a5_on_a4 = str(settings.get("receipt_a5_on_a4", "1")).strip() != "0"
        return cls(
            paper_size=paper,
            bill_title=title,
            show_bill_title=show_bill_title,
            show_actual_amount=show_actual,
            show_terms=True,
            a5_on_a4=a5_on_a4,
        )


def get_paper_format(paper_size: str) -> PaperFormat:
    """Return a validated PaperFormat configuration (defaults to A5)."""
    return PAPER_FORMATS.get((paper_size or "A5").strip().upper(), PAPER_FORMATS["A5"])


def _is_a5_on_a4(options: ReceiptOptions) -> bool:
    """Return True when an A5 bill should be placed at true A5 size onto an A4 sheet."""
    return get_paper_format(options.paper_size).key == "A5" and bool(options.a5_on_a4)


def _build_page_layout(
    fmt: PaperFormat,
    custom_height_mm: float | None = None,
) -> QPageLayout:
    if fmt.page_size_id is not None:
        page_size = QPageSize(fmt.page_size_id)
    else:
        h_mm = max(80.0, custom_height_mm if custom_height_mm else fmt.height_mm)
        page_size = QPageSize(QSizeF(fmt.width_mm, h_mm), QPageSize.Unit.Millimeter)
    m = fmt.margin_mm
    return QPageLayout(
        page_size,
        QPageLayout.Orientation.Portrait,
        QMarginsF(m, m, m, m),
        QPageLayout.Unit.Millimeter,
    )


def _build_sheet_page_layout(
    fmt: PaperFormat,
    options: ReceiptOptions,
    custom_height_mm: float | None = None,
) -> QPageLayout:
    """Build physical output QPageLayout (using A4 carrier sheet when a5_on_a4 is active)."""
    if fmt.key == "A5" and options.a5_on_a4:
        m = fmt.margin_mm
        return QPageLayout(
            QPageSize(QPageSize.PageSizeId.A4),
            QPageLayout.Orientation.Portrait,
            QMarginsF(m, m, m, m),
            QPageLayout.Unit.Millimeter,
        )
    return _build_page_layout(fmt, custom_height_mm=custom_height_mm)


def configure_printer_for_format(
    printer: QPrinter,
    paper_size: str = "A5",
    custom_height_mm: float | None = None,
    a5_on_a4: bool = False,
) -> QPrinter:
    """Configure a QPrinter's page layout for the selected bill paper format."""
    fmt = get_paper_format(paper_size)
    if fmt.key == "A5" and a5_on_a4:
        m = fmt.margin_mm
        layout = QPageLayout(
            QPageSize(QPageSize.PageSizeId.A4),
            QPageLayout.Orientation.Portrait,
            QMarginsF(m, m, m, m),
            QPageLayout.Unit.Millimeter,
        )
    else:
        layout = _build_page_layout(fmt, custom_height_mm=custom_height_mm)
    if not printer.setPageLayout(layout):
        printer.setPageSize(layout.pageSize())
        printer.setPageOrientation(layout.orientation())
        printer.setPageMargins(
            layout.margins(QPageLayout.Unit.Millimeter),
            QPageLayout.Unit.Millimeter,
        )
    return printer


def configure_a5_portrait_printer(printer: QPrinter) -> QPrinter:
    """Configure a QPrinter for A5 Portrait (148 x 210 mm) with standard margins."""
    return configure_printer_for_format(printer, "A5")


def safe_filename_part(raw: str, fallback: str = "invoice") -> str:
    """Sanitize an arbitrary identifier into a safe single path component (no traversal)."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", (raw or "").strip()).strip("._")
    return cleaned or fallback


def _format_money(amount: float, currency: str = "₹") -> str:
    val = float(amount)
    if abs(val) < 0.005:
        val = 0.0
    if val < 0:
        return f"-{currency}{abs(val):,.2f}"
    return f"{currency}{val:,.2f}"


def _compute_discount_and_savings(
    invoice: Invoice,
    include_mrp: bool = True,
) -> tuple[float, float, float]:
    """Return (mrp_discount, mrp_discount_pct, total_saved) in bill currency."""
    actual_total = invoice.actual_total
    auto_diff = (
        round(actual_total - invoice.subtotal, 2)
        if actual_total > invoice.subtotal
        else 0.0
    )
    auto_disc_pct = (
        round((auto_diff / actual_total) * 100.0, 1)
        if (actual_total > 0 and auto_diff > 0)
        else 0.0
    )
    if include_mrp:
        base_saved = auto_diff
    else:
        gross_selling = round(
            sum(it.unit_price * it.quantity for it in invoice.items),
            2,
        )
        base_saved = (
            round(gross_selling - invoice.subtotal, 2)
            if gross_selling > invoice.subtotal
            else 0.0
        )
    bill_disc = max(0.0, float(invoice.discount_amount or 0.0))
    total_saved = round(base_saved + bill_disc, 2)
    return auto_diff, auto_disc_pct, total_saved


_ONES = (
    "",
    "One",
    "Two",
    "Three",
    "Four",
    "Five",
    "Six",
    "Seven",
    "Eight",
    "Nine",
    "Ten",
    "Eleven",
    "Twelve",
    "Thirteen",
    "Fourteen",
    "Fifteen",
    "Sixteen",
    "Seventeen",
    "Eighteen",
    "Nineteen",
)
_TENS = ("", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety")


def _two_digits_words(n: int) -> str:
    if n < 20:
        return _ONES[n]
    ten, one = divmod(n, 10)
    return f"{_TENS[ten]} {_ONES[one]}".strip()


def _three_digits_words(n: int) -> str:
    if n == 0:
        return ""
    hundred, rem = divmod(n, 100)
    parts: list[str] = []
    if hundred:
        parts.append(f"{_ONES[hundred]} Hundred")
    if rem:
        parts.append(_two_digits_words(rem))
    return " ".join(parts)


def _int_to_words_indian(n: int) -> str:
    if n == 0:
        return "Zero"
    parts: list[str] = []
    crore, n = divmod(n, 10_000_000)
    lakh, n = divmod(n, 100_000)
    thousand, rem = divmod(n, 1000)
    if crore:
        parts.append(f"{_int_to_words_indian(crore)} Crore")
    if lakh:
        parts.append(f"{_two_digits_words(lakh)} Lakh")
    if thousand:
        parts.append(f"{_two_digits_words(thousand)} Thousand")
    if rem:
        parts.append(_three_digits_words(rem))
    return " ".join(parts).strip()


def _int_to_words_intl(n: int) -> str:
    if n == 0:
        return "Zero"
    scales = ("", "Thousand", "Million", "Billion", "Trillion")
    parts: list[str] = []
    idx = 0
    while n > 0 and idx < len(scales):
        n, chunk = divmod(n, 1000)
        if chunk:
            chunk_words = _three_digits_words(chunk)
            parts.append(f"{chunk_words} {scales[idx]}".strip())
        idx += 1
    return " ".join(reversed(parts)).strip()


def amount_to_words(amount: float, currency_symbol: str = "₹") -> str:
    """Convert a monetary amount into readable words (Indian numbering for INR/Rupees)."""
    clean_cur = (currency_symbol or "").strip().lower()
    use_indian = clean_cur in ("₹", "rs", "rs.", "inr", "₹.")
    if use_indian:
        major_unit, minor_unit = "Rupees", "Paise"
    elif clean_cur in ("$", "usd"):
        major_unit, minor_unit = "Dollars", "Cents"
    else:
        major_unit = currency_symbol.strip() or "Amount"
        minor_unit = "Cents"

    abs_val = abs(round(float(amount), 2))
    whole = int(abs_val)
    frac = int(round((abs_val - whole) * 100))
    if frac == 100:
        whole += 1
        frac = 0

    converter = _int_to_words_indian if use_indian else _int_to_words_intl
    words = converter(whole)
    prefix = "Minus " if amount < 0 else ""
    if frac > 0:
        frac_words = _two_digits_words(frac)
        return f"{prefix}{major_unit} {words} and {frac_words} {minor_unit} Only"
    return f"{prefix}{major_unit} {words} Only"


def _make_font(pixel_size: float, bold: bool = False, italic: bool = False) -> QFont:
    font = QFont("Segoe UI")
    font.setPixelSize(max(6, int(round(pixel_size))))
    font.setBold(bold)
    font.setItalic(italic)
    font.setKerning(True)
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
    return font


def _measure_text(text: str, font: QFont, max_width: float) -> tuple[float, float]:
    """Measure (width, height) of word-wrapped text in logical pixel units."""
    if not text:
        return 0.0, 0.0
    fm = QFontMetricsF(font)
    rect = fm.boundingRect(
        QRectF(0.0, 0.0, max(10.0, max_width), 10000.0),
        Qt.TextFlag.TextWordWrap,
        text,
    )
    return rect.width(), max(fm.height(), rect.height())


def _draw_text(
    painter: QPainter,
    rect: QRectF,
    text: str,
    font: QFont,
    color: QColor = _INK_DARK,
    flags: Qt.AlignmentFlag | int = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
    wrap: bool = True,
) -> None:
    if not text:
        return
    painter.save()
    painter.setFont(font)
    painter.setPen(color)
    draw_flags = int(flags) | (int(Qt.TextFlag.TextWordWrap) if wrap else 0)
    painter.drawText(rect, draw_flags, text)
    painter.restore()


class _PageBuilder:
    """Collects device-independent vector draw operations split cleanly across pages."""

    def __init__(self, logical_w: float, logical_h: float, unbounded_height: bool = False) -> None:
        self.logical_w = logical_w
        self.logical_h = logical_h
        self.unbounded_height = unbounded_height
        self.pages: list[list[Callable[[QPainter, int, int], None]]] = [[]]
        self.y = 0.0
        self.max_y_used = 0.0

    @property
    def current_page(self) -> list[Callable[[QPainter, int, int], None]]:
        return self.pages[-1]

    def add_op(self, fn: Callable[[QPainter, int, int], None]) -> None:
        self.current_page.append(fn)

    def advance(self, delta: float) -> None:
        self.y += delta
        if self.y > self.max_y_used:
            self.max_y_used = self.y

    def new_page(self) -> None:
        self.pages.append([])
        self.y = 0.0

    def needs_break(self, needed_h: float, bottom_reserve: float = 0.0) -> bool:
        if self.unbounded_height:
            return False
        return (self.y + needed_h) > (self.logical_h - bottom_reserve)


def _table_columns(logical_w: float, show_actual: bool) -> list[tuple[str, float, str, Qt.AlignmentFlag]]:
    """Return (key, x_width, label, alignment) tuples for A5/A4 itemized table."""
    if show_actual:
        specs = [
            ("idx", 0.05, "#", Qt.AlignmentFlag.AlignCenter),
            ("name", 0.33, "Part / Item", Qt.AlignmentFlag.AlignLeft),
            ("qty", 0.07, "Qty", Qt.AlignmentFlag.AlignRight),
            ("actual", 0.16, "MRP", Qt.AlignmentFlag.AlignRight),
            ("disc", 0.09, "Disc %", Qt.AlignmentFlag.AlignRight),
            ("rate", 0.13, "Sell Rate", Qt.AlignmentFlag.AlignRight),
            ("selling", 0.17, "Selling Amt", Qt.AlignmentFlag.AlignRight),
        ]
    else:
        specs = [
            ("idx", 0.06, "#", Qt.AlignmentFlag.AlignCenter),
            ("name", 0.45, "Part / Item", Qt.AlignmentFlag.AlignLeft),
            ("qty", 0.08, "Qty", Qt.AlignmentFlag.AlignRight),
            ("disc", 0.09, "Disc %", Qt.AlignmentFlag.AlignRight),
            ("rate", 0.14, "Sell Rate", Qt.AlignmentFlag.AlignRight),
            ("selling", 0.18, "Selling Amt", Qt.AlignmentFlag.AlignRight),
        ]
    cols: list[tuple[str, float, str, Qt.AlignmentFlag]] = []
    used = 0.0
    for i, (key, frac, label, align) in enumerate(specs):
        w = (logical_w - used) if i == len(specs) - 1 else round(logical_w * frac, 2)
        used += w
        cols.append((key, w, label, align))
    return cols


def _build_standard_pages(
    invoice: Invoice,
    settings: dict[str, str],
    options: ReceiptOptions,
    logical_w: float,
    logical_h: float,
) -> _PageBuilder:
    """Build paginated A5 or A4 Portrait receipt pages with underline, actual & selling amounts."""
    fmt = get_paper_format(options.paper_size)
    s = 1.12 if fmt.key == "A4" else 1.0

    store_name = (settings.get("store_name") or "SS AUTO SPARE PARTS").strip()
    store_addr = (settings.get("store_address") or "").strip()
    store_phone = (settings.get("store_phone") or "").strip()
    store_gstin = (settings.get("store_gstin") or "").strip()
    currency = (settings.get("currency_symbol") or "₹").strip() or "₹"
    footer_msg = (settings.get("receipt_footer") or "Thank you for shopping at SS AUTO SPARE PARTS!").strip()
    terms_msg = (settings.get("receipt_terms") or "").strip() if options.show_terms else ""
    bill_title = (options.bill_title or settings.get("receipt_bill_title") or "TAX INVOICE").strip().upper()

    f_store = _make_font(19.0 * s, bold=True)
    f_title_badge = _make_font(9.5 * s, bold=True)
    f_contact = _make_font(9.0 * s)
    f_meta_lbl = _make_font(9.0 * s, bold=True)
    f_meta_val = _make_font(9.0 * s)
    f_tbl_hdr = _make_font(9.0 * s, bold=True)
    f_item_name = _make_font(9.5 * s, bold=True)
    f_item_sub = _make_font(8.0 * s)
    f_cell = _make_font(9.0 * s)
    f_cell_bold = _make_font(9.2 * s, bold=True)
    f_tot_lbl = _make_font(9.0 * s)
    f_tot_val = _make_font(9.2 * s, bold=True)
    f_grand = _make_font(11.5 * s, bold=True)
    f_small = _make_font(8.0 * s)
    f_words = _make_font(8.6 * s, bold=True)
    f_cont_hdr = _make_font(9.5 * s, bold=True)

    pb = _PageBuilder(logical_w, logical_h, unbounded_height=False)
    footer_reserve = 22.0 * s

    def emit_header() -> None:
        pb.advance(2.0 * s)

        # Store name + explicit crisp black underline directly under store name
        fm_store = QFontMetricsF(f_store)
        store_h = fm_store.height()
        name_w = min(logical_w - 20.0, fm_store.horizontalAdvance(store_name))
        y_name = pb.y

        def draw_store_header(p: QPainter, _pg: int, _tot: int, y0: float = y_name) -> None:
            _draw_text(
                p,
                QRectF(0.0, y0, logical_w, store_h + 2.0),
                store_name,
                f_store,
                _INK_DARK,
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                wrap=False,
            )
            ul_w = min(logical_w - 16.0, name_w + 18.0 * s)
            ul_x = (logical_w - ul_w) / 2.0
            ul_y = y0 + store_h + 1.5 * s
            p.save()
            p.setPen(QPen(_INK_DARK, 1.8 * s))
            p.drawLine(QPointF(ul_x, ul_y), QPointF(ul_x + ul_w, ul_y))
            p.restore()

        pb.add_op(draw_store_header)
        pb.advance(store_h + 5.5 * s)

        # Store address / phone / GSTIN line
        contact_parts = [
            p_str
            for p_str in (
                store_addr,
                f"Ph: {store_phone}" if store_phone else "",
                f"GSTIN: {store_gstin}" if store_gstin else "",
            )
            if p_str
        ]
        if contact_parts:
            contact_line = "  |  ".join(contact_parts)
            _, c_h = _measure_text(contact_line, f_contact, logical_w - 16.0)
            y_c = pb.y
            pb.add_op(
                lambda p, _pg, _tot, y0=y_c, h0=c_h, txt=contact_line: _draw_text(
                    p,
                    QRectF(8.0, y0, logical_w - 16.0, h0 + 2.0),
                    txt,
                    f_contact,
                    _INK_MUTED,
                    Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                )
            )
            pb.advance(c_h + 4.0 * s)

        # Simple black & white Bill Title flanked by crisp horizontal rules (optional)
        if options.show_bill_title and bill_title:
            fm_badge = QFontMetricsF(f_title_badge)
            badge_w = min(logical_w * 0.55, fm_badge.horizontalAdvance(bill_title) + 20.0 * s)
            badge_h = fm_badge.height() + 4.0 * s
            y_b = pb.y

            def draw_bill_title(p: QPainter, _pg: int, _tot: int, y0: float = y_b) -> None:
                bx = (logical_w - badge_w) / 2.0
                mid_y = y0 + badge_h / 2.0
                p.save()
                p.setPen(QPen(_BORDER_LIGHT, 0.9))
                if bx - 8.0 > 0:
                    p.drawLine(QPointF(0.0, mid_y), QPointF(bx - 8.0, mid_y))
                if bx + badge_w + 8.0 < logical_w:
                    p.drawLine(QPointF(bx + badge_w + 8.0, mid_y), QPointF(logical_w, mid_y))
                p.setPen(QPen(_INK_DARK, 1.0))
                p.drawRect(QRectF(bx, y0, badge_w, badge_h))
                p.restore()
                _draw_text(
                    p,
                    QRectF(bx, y0, badge_w, badge_h),
                    bill_title,
                    f_title_badge,
                    _INK_DARK,
                    Qt.AlignmentFlag.AlignCenter,
                    wrap=False,
                )

            pb.add_op(draw_bill_title)
            pb.advance(badge_h + 5.5 * s)

        # Header bottom separator
        y_sep = pb.y
        pb.add_op(
            lambda p, _pg, _tot, y0=y_sep: (
                p.save(),
                p.setPen(QPen(_INK_DARK, 1.4)),
                p.drawLine(QPointF(0.0, y0), QPointF(logical_w, y0)),
                p.restore(),
            )
        )
        pb.advance(7.0 * s)

    def emit_meta_box() -> None:
        pad_x = 8.0 * s
        pad_y = 6.0 * s
        half_w = logical_w * 0.50
        fm_lbl = QFontMetricsF(f_meta_lbl)

        left_rows = [
            ("Invoice No:", invoice.invoice_number, True),
            ("Date & Time:", invoice.created_at, False),
            ("Payment:", invoice.payment_method or "Cash", False),
        ]
        right_rows = [
            ("Customer:", invoice.customer_name or "Walk-in Customer", True),
            ("Phone:", invoice.customer_phone or "-", False),
            ("Vehicle:", invoice.vehicle_info or "-", False),
        ]

        left_lbl_w = max(fm_lbl.horizontalAdvance(lbl) for lbl, _, _ in left_rows) + 8.0 * s
        right_lbl_w = max(fm_lbl.horizontalAdvance(lbl) for lbl, _, _ in right_rows) + 8.0 * s

        def measure_col(rows: list[tuple[str, str, bool]], lbl_w: float) -> tuple[float, list[float]]:
            val_w = half_w - pad_x * 2 - lbl_w
            heights: list[float] = []
            for _lbl, val, is_bold in rows:
                vf = f_meta_lbl if is_bold else f_meta_val
                _, vh = _measure_text(val, vf, val_w)
                heights.append(max(fm_lbl.height(), vh) + 2.5 * s)
            return sum(heights), heights

        lh_tot, lh_list = measure_col(left_rows, left_lbl_w)
        rh_tot, rh_list = measure_col(right_rows, right_lbl_w)
        box_h = max(lh_tot, rh_tot) + pad_y * 2 - 2.5 * s
        y_box = pb.y

        def draw_meta(p: QPainter, _pg: int, _tot: int, y0: float = y_box) -> None:
            p.save()
            p.setBrush(_WHITE)
            p.setPen(QPen(_BORDER, 1.0))
            p.drawRect(QRectF(0.0, y0, logical_w, box_h))
            p.setPen(QPen(_BORDER_LIGHT, 0.9))
            p.drawLine(QPointF(half_w, y0), QPointF(half_w, y0 + box_h))
            p.restore()

            for col_x, rows, row_hs, lbl_w in (
                (0.0, left_rows, lh_list, left_lbl_w),
                (half_w, right_rows, rh_list, right_lbl_w),
            ):
                val_w = half_w - pad_x * 2 - lbl_w
                cy = y0 + pad_y
                for (lbl, val, is_bold), rh in zip(rows, row_hs):
                    _draw_text(
                        p,
                        QRectF(col_x + pad_x, cy, lbl_w, rh),
                        lbl,
                        f_meta_lbl,
                        _INK_MUTED,
                        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
                        wrap=False,
                    )
                    _draw_text(
                        p,
                        QRectF(col_x + pad_x + lbl_w, cy, val_w, rh),
                        val,
                        f_meta_lbl if is_bold else f_meta_val,
                        _INK_DARK,
                        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
                    )
                    cy += rh

        pb.add_op(draw_meta)
        pb.advance(box_h + 8.0 * s)

    cols = _table_columns(logical_w, options.show_actual_amount)
    hdr_h = QFontMetricsF(f_tbl_hdr).height() + 9.0 * s

    def emit_continuation_banner() -> None:
        cont_parts = [store_name]
        if options.show_bill_title and bill_title:
            cont_parts.append(bill_title)
        cont_parts.append(f"{invoice.invoice_number} (Continued)")
        txt = "  •  ".join(cont_parts)
        bh = QFontMetricsF(f_cont_hdr).height() + 6.0 * s
        y0 = pb.y
        pb.add_op(
            lambda p, _pg, _tot, y_start=y0: (
                _draw_text(
                    p,
                    QRectF(0.0, y_start, logical_w, bh),
                    txt,
                    f_cont_hdr,
                    _NAVY,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    wrap=False,
                ),
            )
        )
        pb.advance(bh + 3.0 * s)

    def emit_table_header() -> None:
        y_hdr = pb.y

        def draw_hdr(p: QPainter, _pg: int, _tot: int, y0: float = y_hdr) -> None:
            p.save()
            p.fillRect(QRectF(0.0, y0, logical_w, hdr_h), _BG_HEADER)
            p.setPen(QPen(_NAVY, 1.3))
            p.drawLine(QPointF(0.0, y0), QPointF(logical_w, y0))
            p.drawLine(QPointF(0.0, y0 + hdr_h), QPointF(logical_w, y0 + hdr_h))
            p.setPen(QPen(_BORDER, 0.8))
            p.drawLine(QPointF(0.0, y0), QPointF(0.0, y0 + hdr_h))
            p.drawLine(QPointF(logical_w, y0), QPointF(logical_w, y0 + hdr_h))
            cx = 0.0
            for i, (_key, cw, label, align) in enumerate(cols):
                if i > 0:
                    p.setPen(QPen(_BORDER, 0.8))
                    p.drawLine(QPointF(cx, y0), QPointF(cx, y0 + hdr_h))
                _draw_text(
                    p,
                    QRectF(cx + 4.0 * s, y0, cw - 8.0 * s, hdr_h),
                    label,
                    f_tbl_hdr,
                    _INK_DARK,
                    align | Qt.AlignmentFlag.AlignVCenter,
                    wrap=False,
                )
                cx += cw
            p.restore()

        pb.add_op(draw_hdr)
        pb.advance(hdr_h)

    def start_next_page_with_table_header() -> None:
        pb.new_page()
        emit_continuation_banner()
        emit_table_header()

    emit_header()
    emit_meta_box()
    emit_table_header()

    pad_cx = 4.0 * s
    pad_cy = 4.5 * s
    col_map = {key: cw for key, cw, _, _ in cols}
    name_col_w = col_map["name"] - 2 * pad_cx
    actual_col_w = col_map.get("actual", 80.0) - 2 * pad_cx

    for idx, item in enumerate(invoice.items, start=1):
        meta_bits = [b for b in (item.part_number, item.barcode) if b]
        meta_str = " | ".join(meta_bits)
        _, name_h = _measure_text(item.part_name, f_item_name, name_col_w)
        _, meta_h = _measure_text(meta_str, f_item_sub, name_col_w) if meta_str else (0.0, 0.0)
        desc_h = name_h + (meta_h + 1.5 * s if meta_str else 0.0)

        actual_str = _format_money(item.actual_total, currency)
        actual_sub = f"@ {_format_money(item.unit_mrp, currency)}"
        actual_h = QFontMetricsF(f_cell).height() + QFontMetricsF(f_item_sub).height() + 1.5 * s

        cell_line_h = QFontMetricsF(f_cell_bold).height()
        row_h = max(desc_h, actual_h if options.show_actual_amount else 0.0, cell_line_h) + pad_cy * 2

        if pb.needs_break(row_h, bottom_reserve=footer_reserve):
            start_next_page_with_table_header()

        y_row = pb.y
        is_alt = (idx % 2 == 0)

        def draw_row(
            p: QPainter,
            _pg: int,
            _tot: int,
            y0: float = y_row,
            rh: float = row_h,
            row_idx: int = idx,
            it=item,
            m_str: str = meta_str,
            n_h: float = name_h,
            m_h: float = meta_h,
            act_str: str = actual_str,
            act_sub: str = actual_sub,
        ) -> None:
            p.save()
            p.setPen(QPen(_BORDER_LIGHT, 0.7))
            p.drawLine(QPointF(0.0, y0 + rh), QPointF(logical_w, y0 + rh))
            p.setPen(QPen(_BORDER, 0.9))
            p.drawLine(QPointF(0.0, y0), QPointF(0.0, y0 + rh))
            p.drawLine(QPointF(logical_w, y0), QPointF(logical_w, y0 + rh))

            cx = 0.0
            eff_disc = it.effective_discount_percent
            for i, (key, cw, _lbl, align) in enumerate(cols):
                if i > 0:
                    p.setPen(QPen(_BORDER_LIGHT, 0.7))
                    p.drawLine(QPointF(cx, y0), QPointF(cx, y0 + rh))

                cell_rect = QRectF(cx + pad_cx, y0 + pad_cy, cw - 2 * pad_cx, rh - 2 * pad_cy)
                if key == "idx":
                    _draw_text(p, cell_rect, str(row_idx), f_cell, _INK_MUTED, align | Qt.AlignmentFlag.AlignTop, wrap=False)
                elif key == "name":
                    _draw_text(p, QRectF(cell_rect.left(), cell_rect.top(), cell_rect.width(), n_h + 1.0), it.part_name, f_item_name, _INK_DARK)
                    if m_str:
                        _draw_text(
                            p,
                            QRectF(cell_rect.left(), cell_rect.top() + n_h + 1.5 * s, cell_rect.width(), m_h + 1.0),
                            m_str,
                            f_item_sub,
                            _INK_FAINT,
                        )
                elif key == "qty":
                    _draw_text(p, cell_rect, str(it.quantity), f_cell, _INK_DARK, align | Qt.AlignmentFlag.AlignTop, wrap=False)
                elif key == "actual":
                    top_h = QFontMetricsF(f_cell).height()
                    _draw_text(p, QRectF(cell_rect.left(), cell_rect.top(), actual_col_w, top_h + 1.0), act_str, f_cell_bold, _INK_DARK, align | Qt.AlignmentFlag.AlignTop, wrap=False)
                    _draw_text(p, QRectF(cell_rect.left(), cell_rect.top() + top_h + 1.0 * s, actual_col_w, QFontMetricsF(f_item_sub).height() + 1.0), act_sub, f_item_sub, _INK_FAINT, align | Qt.AlignmentFlag.AlignTop, wrap=False)
                elif key == "rate":
                    _draw_text(p, cell_rect, _format_money(it.unit_price, currency), f_cell, _INK_DARK, align | Qt.AlignmentFlag.AlignTop, wrap=False)
                elif key == "disc":
                    disc_txt = f"{eff_disc:.1f}%" if eff_disc > 0 else "-"
                    _draw_text(p, cell_rect, disc_txt, f_cell_bold if eff_disc > 0 else f_cell, _INK_DARK if eff_disc > 0 else _INK_MUTED, align | Qt.AlignmentFlag.AlignTop, wrap=False)
                elif key == "selling":
                    _draw_text(p, cell_rect, _format_money(it.line_total, currency), f_cell_bold, _INK_DARK, align | Qt.AlignmentFlag.AlignTop, wrap=False)
                cx += cw
            p.restore()

        pb.add_op(draw_row)
        pb.advance(row_h)

    # Table totals footer row
    total_qty = sum(it.quantity for it in invoice.items)
    actual_total = invoice.actual_total
    auto_diff, auto_disc_pct, total_saved = _compute_discount_and_savings(
        invoice, include_mrp=options.show_actual_amount
    )
    tot_row_h = QFontMetricsF(f_cell_bold).height() + 9.0 * s
    if pb.needs_break(tot_row_h, bottom_reserve=footer_reserve):
        start_next_page_with_table_header()

    y_tot_row = pb.y

    def draw_table_footer_row(p: QPainter, _pg: int, _tot: int, y0: float = y_tot_row) -> None:
        p.save()
        p.setBrush(_WHITE)
        p.setPen(QPen(_INK_DARK, 1.2))
        p.drawRect(QRectF(0.0, y0, logical_w, tot_row_h))
        cx = 0.0
        for i, (key, cw, _lbl, align) in enumerate(cols):
            if i > 0:
                p.setPen(QPen(_BORDER_LIGHT, 0.8))
                p.drawLine(QPointF(cx, y0), QPointF(cx, y0 + tot_row_h))
            rect = QRectF(cx + pad_cx, y0, cw - 2 * pad_cx, tot_row_h)
            if key == "name":
                _draw_text(p, rect, f"Total ({len(invoice.items)} item{'s' if len(invoice.items) != 1 else ''})", f_cell_bold, _INK_DARK, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, wrap=False)
            elif key == "qty":
                _draw_text(p, rect, str(total_qty), f_cell_bold, _INK_DARK, align | Qt.AlignmentFlag.AlignVCenter, wrap=False)
            elif key == "actual":
                _draw_text(p, rect, _format_money(actual_total, currency), f_cell_bold, _INK_DARK, align | Qt.AlignmentFlag.AlignVCenter, wrap=False)
            elif key == "disc" and auto_disc_pct > 0:
                _draw_text(p, rect, f"{auto_disc_pct:.1f}%", f_cell_bold, _INK_DARK, align | Qt.AlignmentFlag.AlignVCenter, wrap=False)
            elif key == "selling":
                _draw_text(p, rect, _format_money(invoice.subtotal, currency), f_cell_bold, _INK_DARK, align | Qt.AlignmentFlag.AlignVCenter, wrap=False)
            cx += cw
        p.restore()

    pb.add_op(draw_table_footer_row)
    pb.advance(tot_row_h + 10.0 * s)

    # Lower Summary Block: Left (Words / Notes / Terms) + Right (Financial Totals)
    gap = 10.0 * s
    left_w = (logical_w - gap) * 0.52
    right_w = logical_w - gap - left_w
    right_x = left_w + gap

    words_str = amount_to_words(invoice.grand_total, currency)
    _, words_h = _measure_text(words_str, f_words, left_w - 14.0 * s)
    notes_str = (invoice.notes or "").strip()
    _, notes_h = _measure_text(f"Notes: {notes_str}", f_small, left_w - 14.0 * s) if notes_str else (0.0, 0.0)
    _, terms_h = _measure_text(f"Terms: {terms_msg}", f_small, left_w - 14.0 * s) if terms_msg else (0.0, 0.0)

    items_line = f"Items: {len(invoice.items)}   |   Total Qty: {total_qty}"
    items_line_h = QFontMetricsF(f_small).height()
    words_lbl_h = QFontMetricsF(f_small).height()
    left_content_h = (
        6.0 * s
        + items_line_h
        + 4.0 * s
        + words_lbl_h
        + 2.0 * s
        + words_h
        + (5.0 * s + notes_h if notes_str else 0.0)
        + (5.0 * s + terms_h if terms_msg else 0.0)
        + 7.0 * s
    )

    summary_rows: list[tuple[str, str, str]] = []
    saved_inserted = False
    if options.show_actual_amount:
        summary_rows.append(("MRP (Total):", _format_money(actual_total, currency), "mrp"))
        if auto_diff > 0:
            summary_rows.append((f"Discount ({auto_disc_pct:.1f}%):", f"-{_format_money(auto_diff, currency)}", "normal"))
            if total_saved > 0 and invoice.discount_amount <= 0:
                summary_rows.append(("You Saved:", _format_money(total_saved, currency), "saved"))
                saved_inserted = True
    summary_rows.append(("Selling Subtotal:", _format_money(invoice.subtotal, currency), "normal"))
    if invoice.discount_amount > 0:
        summary_rows.append(("Bill Discount:", f"-{_format_money(invoice.discount_amount, currency)}", "normal"))
        if total_saved > 0 and not saved_inserted:
            summary_rows.append(("You Saved:", _format_money(total_saved, currency), "saved"))
            saved_inserted = True
    if total_saved > 0 and not saved_inserted:
        summary_rows.append(("You Saved:", _format_money(total_saved, currency), "saved"))
    taxable_val = max(0.0, round(invoice.subtotal - invoice.discount_amount, 2))
    if invoice.tax_percent > 0 or invoice.tax_amount > 0:
        summary_rows.append(("Taxable Value:", _format_money(taxable_val, currency), "normal"))
        summary_rows.append((f"GST / Tax ({invoice.tax_percent:.1f}%):", _format_money(invoice.tax_amount, currency), "normal"))
        if invoice.tax_amount > 0:
            half_pct = invoice.tax_percent / 2.0
            half_amt = invoice.tax_amount / 2.0
            summary_rows.append((f"  CGST {half_pct:.1f}% + SGST {half_pct:.1f}%:", f"{_format_money(half_amt, currency)} + {_format_money(half_amt, currency)}", "sub_gst"))

    row_line_h = QFontMetricsF(f_tot_val).height() + 5.0 * s
    grand_band_h = QFontMetricsF(f_grand).height() + 10.0 * s
    right_content_h = 8.0 * s + len(summary_rows) * row_line_h + grand_band_h
    summary_box_h = max(left_content_h, right_content_h)

    _, thank_h = _measure_text(footer_msg, f_small, logical_w - 75.0 * s)
    thank_block_h = 4.0 * s + max(16.0 * s, thank_h) + 4.0 * s
    total_tail_h = summary_box_h + 6.0 * s + thank_block_h

    if pb.needs_break(total_tail_h, bottom_reserve=4.0 * s):
        pb.new_page()
        emit_continuation_banner()

    y_sum = pb.y

    def draw_summary_boxes(p: QPainter, _pg: int, _tot: int, y0: float = y_sum) -> None:
        # Left box: Qty, Amount in Words, Notes, Terms
        p.save()
        p.setBrush(_BG_TINT)
        p.setPen(QPen(_BORDER, 1.0))
        p.drawRect(QRectF(0.0, y0, left_w, summary_box_h))
        p.restore()

        ly = y0 + 6.0 * s
        lx = 7.0 * s
        lw = left_w - 14.0 * s
        _draw_text(p, QRectF(lx, ly, lw, items_line_h + 1.0), items_line, f_small, _INK_MUTED, wrap=False)
        ly += items_line_h + 4.0 * s
        _draw_text(p, QRectF(lx, ly, lw, words_lbl_h + 1.0), "Amount in Words:", f_small, _INK_MUTED, wrap=False)
        ly += words_lbl_h + 2.0 * s
        _draw_text(p, QRectF(lx, ly, lw, words_h + 2.0), words_str, f_words, _INK_DARK)
        ly += words_h + 5.0 * s
        if notes_str:
            _draw_text(p, QRectF(lx, ly, lw, notes_h + 2.0), f"Notes: {notes_str}", f_small, _INK_MUTED)
            ly += notes_h + 5.0 * s
        if terms_msg:
            _draw_text(p, QRectF(lx, ly, lw, terms_h + 2.0), f"Terms: {terms_msg}", f_small, _INK_FAINT)

        # Right box: MRP, Discount, Selling Subtotal, You Saved, GST, Grand Total
        p.save()
        p.setBrush(_WHITE)
        p.setPen(QPen(_BORDER, 1.0))
        p.drawRect(QRectF(right_x, y0, right_w, summary_box_h))
        p.restore()

        ry = y0 + 2.0 * s
        rx = right_x + 8.0 * s
        rw = right_w - 16.0 * s
        for idx_r, (lbl, val, row_style) in enumerate(summary_rows):
            is_sub_gst = row_style == "sub_gst"
            is_mrp = row_style == "mrp"
            is_saved = row_style == "saved"
            if is_mrp:
                p.save()
                p.setPen(QPen(_BORDER_LIGHT, 0.8))
                p.drawLine(QPointF(right_x, ry + row_line_h), QPointF(right_x + right_w, ry + row_line_h))
                p.restore()
            elif is_saved:
                p.save()
                p.setPen(QPen(_INK_DARK, 0.9))
                if idx_r > 0:
                    p.drawLine(QPointF(right_x, ry), QPointF(right_x + right_w, ry))
                p.drawLine(QPointF(right_x, ry + row_line_h), QPointF(right_x + right_w, ry + row_line_h))
                p.restore()
            font_l = f_small if is_sub_gst else (f_tot_val if (is_mrp or is_saved) else f_tot_lbl)
            font_v = f_small if is_sub_gst else (f_tot_val if (is_mrp or is_saved) else f_tot_lbl)
            col_l = _INK_FAINT if is_sub_gst else (_INK_DARK if (is_mrp or is_saved) else _INK_MUTED)
            col_v = _INK_FAINT if is_sub_gst else _INK_DARK
            _draw_text(p, QRectF(rx, ry, rw * 0.56, row_line_h), lbl, font_l, col_l, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, wrap=False)
            _draw_text(p, QRectF(rx + rw * 0.56, ry, rw * 0.44, row_line_h), val, font_v, col_v, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, wrap=False)
            ry += row_line_h

        gy = y0 + summary_box_h - grand_band_h
        p.save()
        p.setPen(QPen(_INK_DARK, 1.4))
        p.drawLine(QPointF(right_x, gy), QPointF(right_x + right_w, gy))
        p.restore()
        _draw_text(p, QRectF(rx, gy, rw * 0.50, grand_band_h), "Grand Total:", f_grand, _INK_DARK, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, wrap=False)
        _draw_text(p, QRectF(rx + rw * 0.50, gy, rw * 0.50, grand_band_h), _format_money(invoice.grand_total, currency), f_grand, _INK_DARK, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, wrap=False)

    pb.add_op(draw_summary_boxes)
    pb.advance(summary_box_h + 6.0 * s)

    # Thank-you footer placed directly below the summary boxes on the final page
    y_thank = pb.y

    def draw_thank_footer(
        p: QPainter,
        page_num: int,
        total_pages: int,
        fy: float = y_thank,
        th: float = thank_h,
    ) -> None:
        p.save()
        dash_pen = QPen(_BORDER, 1.0, Qt.PenStyle.DashLine)
        p.setPen(dash_pen)
        p.drawLine(QPointF(0.0, fy), QPointF(logical_w, fy))
        p.restore()
        _draw_text(
            p,
            QRectF(0.0, fy + 4.0 * s, logical_w - 75.0 * s, max(16.0 * s, th) + 2.0),
            footer_msg,
            f_small,
            _INK_MUTED,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
        )
        _draw_text(
            p,
            QRectF(logical_w - 72.0 * s, fy + 4.0 * s, 72.0 * s, 16.0 * s),
            f"Page {page_num} of {total_pages}",
            f_small,
            _INK_FAINT,
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop,
            wrap=False,
        )

    pb.add_op(draw_thank_footer)
    pb.advance(thank_block_h)

    # Earlier continuation pages still keep a subtle bottom rule + page number
    if len(pb.pages) > 1:
        cont_footer_y = logical_h - footer_reserve + 4.0 * s
        for page_ops in pb.pages[:-1]:
            def draw_cont_footer(
                p: QPainter,
                page_num: int,
                total_pages: int,
                fy: float = cont_footer_y,
            ) -> None:
                p.save()
                p.setPen(QPen(_BORDER, 1.0, Qt.PenStyle.DashLine))
                p.drawLine(QPointF(0.0, fy), QPointF(logical_w, fy))
                p.restore()
                _draw_text(
                    p,
                    QRectF(0.0, fy + 4.0 * s, logical_w - 75.0 * s, 16.0 * s),
                    "Continued on next page...",
                    f_small,
                    _INK_FAINT,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    wrap=False,
                )
                _draw_text(
                    p,
                    QRectF(logical_w - 72.0 * s, fy + 4.0 * s, 72.0 * s, 16.0 * s),
                    f"Page {page_num} of {total_pages}",
                    f_small,
                    _INK_FAINT,
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                    wrap=False,
                )

            page_ops.append(draw_cont_footer)

    return pb


def _build_thermal_pages(
    invoice: Invoice,
    settings: dict[str, str],
    options: ReceiptOptions,
    logical_w: float,
    logical_h: float,
    continuous: bool = True,
) -> _PageBuilder:
    """Build 80mm thermal POS receipt pages (continuous roll or paginated)."""
    store_name = (settings.get("store_name") or "SS AUTO SPARE PARTS").strip()
    store_addr = (settings.get("store_address") or "").strip()
    store_phone = (settings.get("store_phone") or "").strip()
    store_gstin = (settings.get("store_gstin") or "").strip()
    currency = (settings.get("currency_symbol") or "₹").strip() or "₹"
    footer_msg = (settings.get("receipt_footer") or "Thank you!").strip()
    terms_msg = (settings.get("receipt_terms") or "").strip() if options.show_terms else ""
    bill_title = (options.bill_title or settings.get("receipt_bill_title") or "TAX INVOICE").strip().upper()

    f_store = _make_font(15.0, bold=True)
    f_badge = _make_font(9.0, bold=True)
    f_body = _make_font(8.8)
    f_bold = _make_font(9.0, bold=True)
    f_sub = _make_font(7.8)
    f_grand = _make_font(11.0, bold=True)

    pb = _PageBuilder(logical_w, logical_h, unbounded_height=continuous)

    def add_dash(gap_before: float = 3.0, gap_after: float = 4.0) -> None:
        pb.advance(gap_before)
        y0 = pb.y
        pb.add_op(
            lambda p, _pg, _tot, yy=y0: (
                p.save(),
                p.setPen(QPen(_INK_MUTED, 0.9, Qt.PenStyle.DashLine)),
                p.drawLine(QPointF(0.0, yy), QPointF(logical_w, yy)),
                p.restore(),
            )
        )
        pb.advance(gap_after)

    # Store name with crisp underline
    fm_store = QFontMetricsF(f_store)
    _, sh = _measure_text(store_name, f_store, logical_w)
    name_w = min(logical_w - 8.0, fm_store.horizontalAdvance(store_name))
    y_st = pb.y

    def draw_th_store(p: QPainter, _pg: int, _tot: int, y0: float = y_st) -> None:
        _draw_text(p, QRectF(0.0, y0, logical_w, sh + 2.0), store_name, f_store, _INK_DARK, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        ul_w = min(logical_w - 8.0, name_w + 10.0)
        ul_x = (logical_w - ul_w) / 2.0
        ul_y = y0 + sh + 1.0
        p.save()
        p.setPen(QPen(_INK_DARK, 1.5))
        p.drawLine(QPointF(ul_x, ul_y), QPointF(ul_x + ul_w, ul_y))
        p.restore()

    pb.add_op(draw_th_store)
    pb.advance(sh + 5.0)

    for line in (
        store_addr,
        f"Ph: {store_phone}" if store_phone else "",
        f"GSTIN: {store_gstin}" if store_gstin else "",
    ):
        if line:
            _, lh = _measure_text(line, f_sub, logical_w)
            yl = pb.y
            pb.add_op(lambda p, _pg, _tot, y0=yl, h0=lh, t=line: _draw_text(p, QRectF(0.0, y0, logical_w, h0 + 1.0), t, f_sub, _INK_MUTED, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop))
            pb.advance(lh + 1.5)

    if options.show_bill_title and bill_title:
        bh = QFontMetricsF(f_badge).height() + 4.0
        yb = pb.y
        pb.add_op(
            lambda p, _pg, _tot, y0=yb: (
                p.save(),
                p.fillRect(QRectF(0.0, y0, logical_w, bh), _BG_HEADER),
                p.restore(),
                _draw_text(p, QRectF(0.0, y0, logical_w, bh), bill_title, f_badge, _INK_DARK, Qt.AlignmentFlag.AlignCenter, wrap=False),
            )
        )
        pb.advance(bh + 2.0)
    add_dash(2.0, 4.0)

    # Meta lines
    for lbl, val in (
        ("Bill No:", invoice.invoice_number),
        ("Date:", invoice.created_at),
        ("Customer:", invoice.customer_name or "Walk-in"),
        ("Phone:", invoice.customer_phone or "-"),
        ("Vehicle:", invoice.vehicle_info or "-"),
        ("Pay Mode:", invoice.payment_method or "Cash"),
    ):
        _, mh = _measure_text(f"{lbl} {val}", f_body, logical_w)
        ym = pb.y
        pb.add_op(
            lambda p, _pg, _tot, y0=ym, h0=mh, l=lbl, v=val: (
                _draw_text(p, QRectF(0.0, y0, 62.0, h0 + 1.0), l, f_bold, _INK_MUTED, wrap=False),
                _draw_text(p, QRectF(62.0, y0, logical_w - 62.0, h0 + 1.0), v, f_body, _INK_DARK),
            )
        )
        pb.advance(mh + 1.5)

    add_dash(3.0, 4.0)

    # Items header
    ih = QFontMetricsF(f_bold).height()
    yi = pb.y
    pb.add_op(
        lambda p, _pg, _tot, y0=yi: (
            _draw_text(p, QRectF(0.0, y0, logical_w * 0.58, ih + 1.0), "Item / Details", f_bold, _INK_DARK, wrap=False),
            _draw_text(p, QRectF(logical_w * 0.58, y0, logical_w * 0.42, ih + 1.0), "Selling Amt", f_bold, _INK_DARK, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop, wrap=False),
        )
    )
    pb.advance(ih + 2.0)
    add_dash(1.0, 4.0)

    for idx, item in enumerate(invoice.items, start=1):
        title = f"{idx}. {item.part_name}"
        _, th = _measure_text(title, f_bold, logical_w)
        meta_bits = [b for b in (item.part_number, item.barcode) if b]
        meta_str = " | ".join(meta_bits)
        _, mh = _measure_text(meta_str, f_sub, logical_w) if meta_str else (0.0, 0.0)

        left_detail = f"Qty {item.quantity} x {_format_money(item.unit_price, currency)}"
        eff_disc = item.effective_discount_percent
        if eff_disc > 0:
            left_detail += f" (Disc {eff_disc:.1f}%)"
        if options.show_actual_amount:
            left_detail += f"\nMRP: {_format_money(item.actual_total, currency)} (@{_format_money(item.unit_mrp, currency)})"
        _, dh = _measure_text(left_detail, f_sub, logical_w * 0.65)
        item_tot_h = th + (mh + 1.0 if meta_str else 0.0) + dh + 5.0

        if pb.needs_break(item_tot_h, bottom_reserve=10.0):
            pb.new_page()

        y_it = pb.y

        def draw_th_item(
            p: QPainter,
            _pg: int,
            _tot: int,
            y0: float = y_it,
            t_txt: str = title,
            t_h: float = th,
            m_txt: str = meta_str,
            m_h: float = mh,
            d_txt: str = left_detail,
            d_h: float = dh,
            sell_txt: str = _format_money(item.line_total, currency),
        ) -> None:
            cy = y0
            _draw_text(p, QRectF(0.0, cy, logical_w, t_h + 1.0), t_txt, f_bold, _INK_DARK)
            cy += t_h
            if m_txt:
                _draw_text(p, QRectF(6.0, cy, logical_w - 6.0, m_h + 1.0), m_txt, f_sub, _INK_FAINT)
                cy += m_h + 1.0
            _draw_text(p, QRectF(6.0, cy, logical_w * 0.65, d_h + 2.0), d_txt, f_sub, _INK_MUTED)
            _draw_text(p, QRectF(logical_w * 0.65, cy, logical_w * 0.35, d_h + 2.0), sell_txt, f_bold, _INK_DARK, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop, wrap=False)

        pb.add_op(draw_th_item)
        pb.advance(item_tot_h)

    add_dash(2.0, 4.0)

    # Totals
    actual_total = invoice.actual_total
    auto_diff, auto_disc_pct, total_saved = _compute_discount_and_savings(
        invoice, include_mrp=options.show_actual_amount
    )
    tot_lines: list[tuple[str, str, bool]] = []
    if options.show_actual_amount:
        tot_lines.append(("MRP (Total):", _format_money(actual_total, currency), True))
        if auto_diff > 0:
            tot_lines.append((f"Discount ({auto_disc_pct:.1f}%):", f"-{_format_money(auto_diff, currency)}", False))
    tot_lines.append(("Selling Subtotal:", _format_money(invoice.subtotal, currency), False))
    if invoice.discount_amount > 0:
        tot_lines.append(("Discount:", f"-{_format_money(invoice.discount_amount, currency)}", False))
    if invoice.tax_percent > 0 or invoice.tax_amount > 0:
        tot_lines.append((f"Tax ({invoice.tax_percent:.1f}%):", _format_money(invoice.tax_amount, currency), False))

    line_h = QFontMetricsF(f_body).height() + 2.0
    for lbl, val, is_b in tot_lines:
        if pb.needs_break(line_h, bottom_reserve=10.0):
            pb.new_page()
        yt = pb.y
        pb.add_op(
            lambda p, _pg, _tot, y0=yt, l=lbl, v=val, b=is_b: (
                _draw_text(p, QRectF(0.0, y0, logical_w * 0.58, line_h), l, f_bold if b else f_body, _INK_DARK if b else _INK_MUTED, wrap=False),
                _draw_text(p, QRectF(logical_w * 0.55, y0, logical_w * 0.45, line_h), v, f_bold if b else f_body, _INK_DARK, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop, wrap=False),
            )
        )
        pb.advance(line_h)

    gh = QFontMetricsF(f_grand).height() + 4.0
    sv_h = (QFontMetricsF(f_bold).height() + 6.0) if total_saved > 0 else 0.0
    grand_block_h = 6.0 + gh + 4.0 + ((sv_h + 4.0) if total_saved > 0 else 0.0)
    if pb.needs_break(grand_block_h, bottom_reserve=10.0):
        pb.new_page()

    add_dash(2.0, 4.0)
    yg = pb.y
    pb.add_op(
        lambda p, _pg, _tot, y0=yg: (
            _draw_text(p, QRectF(0.0, y0, logical_w * 0.55, gh), "GRAND TOTAL:", f_grand, _INK_DARK, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, wrap=False),
            _draw_text(p, QRectF(logical_w * 0.45, y0, logical_w * 0.55, gh), _format_money(invoice.grand_total, currency), f_grand, _INK_DARK, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, wrap=False),
        )
    )
    pb.advance(gh + 4.0)

    if total_saved > 0:
        ysv = pb.y
        pb.add_op(
            lambda p, _pg, _tot, y0=ysv, h0=sv_h, val=_format_money(total_saved, currency): (
                p.save(),
                p.setBrush(_WHITE),
                p.setPen(QPen(_INK_DARK, 1.0)),
                p.drawRect(QRectF(0.0, y0, logical_w, h0)),
                p.restore(),
                _draw_text(p, QRectF(6.0, y0, logical_w * 0.52, h0), "You Saved:", f_bold, _INK_DARK, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, wrap=False),
                _draw_text(p, QRectF(logical_w * 0.50, y0, logical_w * 0.50 - 6.0, h0), val, f_bold, _INK_DARK, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, wrap=False),
            )
        )
        pb.advance(sv_h + 4.0)

    words = amount_to_words(invoice.grand_total, currency)
    _, wh = _measure_text(words, f_sub, logical_w)
    if pb.needs_break(wh + 6.0, bottom_reserve=10.0):
        pb.new_page()
    yw = pb.y
    pb.add_op(lambda p, _pg, _tot, y0=yw, h0=wh: _draw_text(p, QRectF(0.0, y0, logical_w, h0 + 2.0), words, f_sub, _INK_MUTED))
    pb.advance(wh + 4.0)

    if invoice.notes:
        n_txt = f"Notes: {invoice.notes.strip()}"
        _, nh = _measure_text(n_txt, f_sub, logical_w)
        if pb.needs_break(nh + 5.0, bottom_reserve=10.0):
            pb.new_page()
        yn = pb.y
        pb.add_op(lambda p, _pg, _tot, y0=yn, h0=nh, t=n_txt: _draw_text(p, QRectF(0.0, y0, logical_w, h0 + 2.0), t, f_sub, _INK_MUTED))
        pb.advance(nh + 3.0)

    if terms_msg:
        _, tmh = _measure_text(terms_msg, f_sub, logical_w)
        if pb.needs_break(tmh + 5.0, bottom_reserve=10.0):
            pb.new_page()
        ytm = pb.y
        pb.add_op(lambda p, _pg, _tot, y0=ytm, h0=tmh: _draw_text(p, QRectF(0.0, y0, logical_w, h0 + 2.0), terms_msg, f_sub, _INK_FAINT, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop))
        pb.advance(tmh + 3.0)

    _, fh = _measure_text(footer_msg, f_sub, logical_w)
    if pb.needs_break(fh + 14.0, bottom_reserve=4.0):
        pb.new_page()
    add_dash(2.0, 4.0)
    yf = pb.y
    pb.add_op(lambda p, _pg, _tot, y0=yf, h0=fh: _draw_text(p, QRectF(0.0, y0, logical_w, h0 + 2.0), footer_msg, f_sub, _INK_MUTED, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop))
    pb.advance(fh + 8.0)

    return pb


def _plan_receipt_pages(
    invoice: Invoice,
    settings: dict[str, str],
    options: ReceiptOptions,
    logical_w: float,
    logical_h: float,
    continuous_thermal: bool = True,
) -> _PageBuilder:
    fmt = get_paper_format(options.paper_size)
    if fmt.key == "THERMAL_80":
        return _build_thermal_pages(invoice, settings, options, logical_w, logical_h, continuous=continuous_thermal)
    return _build_standard_pages(invoice, settings, options, logical_w, logical_h)


def _device_is_larger_than_a5(device: QPaintDevice, fmt: PaperFormat) -> bool:
    """Return True when an A5 bill is being painted onto a physically wider & taller sheet (e.g. A4)."""
    if fmt.key != "A5":
        return False
    if isinstance(device, (QPdfWriter, QPrinter)):
        raw_res = int(device.resolution())
        raw_log = int(device.logicalDpiX()) if hasattr(device, "logicalDpiX") else 0
        dpi = raw_res if raw_res > 0 else (raw_log if raw_log > 0 else 72)
        rect = device.pageLayout().paintRectPixels(dpi)
        avail_w = float(rect.width()) if rect.width() > 0 else float(device.width())
        avail_h = float(rect.height()) if rect.height() > 0 else float(device.height())
        if isinstance(device, QPrinter) and device.paintingActive():
            if device.width() > 0:
                avail_w = min(avail_w, float(device.width())) if avail_w > 0 else float(device.width())
            if device.height() > 0:
                avail_h = min(avail_h, float(device.height())) if avail_h > 0 else float(device.height())
        desired_w_px = (fmt.printable_width_mm / 25.4) * dpi
        desired_h_px = (fmt.printable_height_mm / 25.4) * dpi
        return avail_w > desired_w_px * 1.04 and avail_h > desired_h_px * 1.04
    return False


def _draw_a5_cut_guides(
    painter: QPainter,
    fmt: PaperFormat,
    logical_w: float,
    logical_h: float,
) -> None:
    """Draw faint dashed A5 (148 x 210 mm) cut-boundary lines when placing A5 on an A4 sheet."""
    mm_to_logical = logical_w / fmt.printable_width_mm
    margin_l = fmt.margin_mm * mm_to_logical
    cut_x = logical_w + margin_l
    cut_y = logical_h + margin_l
    painter.save()
    painter.setPen(QPen(QColor("#B0B8C4"), 0.85, Qt.PenStyle.DashLine))
    painter.drawLine(QPointF(cut_x, 0.0), QPointF(cut_x, cut_y))
    painter.drawLine(QPointF(0.0, cut_y), QPointF(cut_x, cut_y))
    painter.restore()


def _compute_device_draw_box(
    device: QPaintDevice,
    fmt: PaperFormat,
) -> tuple[float, float, float]:
    """
    Return (scale, logical_w, logical_h) tailored to a QPdfWriter or QPrinter.

    Preserves physical A5 / 80mm width & height even on A4 or Letter paper.
    """
    if isinstance(device, (QPdfWriter, QPrinter)):
        raw_res = int(device.resolution())
        raw_log = int(device.logicalDpiX()) if hasattr(device, "logicalDpiX") else 0
        dpi = raw_res if raw_res > 0 else (raw_log if raw_log > 0 else 72)
        rect = device.pageLayout().paintRectPixels(dpi)
        avail_w = float(rect.width())
        avail_h = float(rect.height())
        if avail_w <= 0 or avail_h <= 0:
            avail_w = float(device.width())
            avail_h = float(device.height())
        elif isinstance(device, QPrinter) and device.paintingActive():
            if device.width() > 0:
                avail_w = min(avail_w, float(device.width()))
            if device.height() > 0:
                avail_h = min(avail_h, float(device.height()))
        desired_w_px = (fmt.printable_width_mm / 25.4) * dpi
        desired_h_px = (fmt.printable_height_mm / 25.4) * dpi
        if fmt.key in ("A5", "THERMAL_80") and avail_w > desired_w_px * 1.04:
            target_w = desired_w_px
            target_h = min(avail_h, desired_h_px) if fmt.key == "A5" else avail_h
        else:
            target_w = avail_w
            target_h = avail_h
            if fmt.key == "A5" and avail_h > desired_h_px * 1.04:
                target_h = desired_h_px
    else:
        target_w = float(device.width())
        target_h = float(device.height())

    scale = target_w / fmt.logical_width
    logical_h = target_h / scale if scale > 0 else fmt.default_logical_height
    return scale, fmt.logical_width, logical_h


def paint_receipt_to_device(
    device: QPaintDevice,
    invoice: Invoice,
    settings: dict[str, str],
    options: ReceiptOptions | None = None,
    preserve_printer_layout: bool = False,
    page_range: tuple[int, int] | None = None,
) -> int:
    """Paint the full multi-page bill (or selected 1-based page range) vectorially onto a QPdfWriter or QPrinter."""
    opts = options or ReceiptOptions.from_settings(settings)
    fmt = get_paper_format(opts.paper_size)
    use_a5_on_a4 = _is_a5_on_a4(opts)

    if isinstance(device, QPdfWriter):
        device.setResolution(300)
        if fmt.key == "THERMAL_80":
            probe = _plan_receipt_pages(invoice, settings, opts, fmt.logical_width, 5000.0, continuous_thermal=True)
            needed_mm = (probe.max_y_used / fmt.logical_width) * fmt.printable_width_mm + 2.0 * fmt.margin_mm + 4.0
            device.setPageLayout(_build_page_layout(fmt, custom_height_mm=max(90.0, needed_mm)))
        else:
            device.setPageLayout(_build_sheet_page_layout(fmt, opts))
    elif isinstance(device, QPrinter) and not preserve_printer_layout:
        configure_printer_for_format(device, fmt.key, a5_on_a4=use_a5_on_a4)

    def _selected_indices(total_pages: int) -> list[int]:
        if total_pages <= 0:
            return []
        if page_range is not None:
            start_p = max(1, min(total_pages, int(page_range[0])))
            end_p = max(start_p, min(total_pages, int(page_range[1])))
            return list(range(start_p - 1, end_p))
        return list(range(total_pages))

    if isinstance(device, QPrinter):
        # Begin QPainter on QPrinter first so live Win32 DC DPI & pageLayout metrics are initialized.
        painter = QPainter()
        if not painter.begin(device):
            raise RuntimeError("Could not start painting onto the selected print/PDF device.")
        try:
            scale, logical_w, logical_h = _compute_device_draw_box(device, fmt)
            if scale <= 0:
                return 0
            pb = _plan_receipt_pages(
                invoice,
                settings,
                opts,
                logical_w,
                logical_h,
                continuous_thermal=False,
            )
            total_pages = len(pb.pages)
            indices = _selected_indices(total_pages)
            draw_cut_guides = use_a5_on_a4 or _device_is_larger_than_a5(device, fmt)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
            for out_idx, page_idx in enumerate(indices):
                if out_idx > 0:
                    device.newPage()
                painter.save()
                painter.scale(scale, scale)
                for op in pb.pages[page_idx]:
                    op(painter, page_idx + 1, total_pages)
                if draw_cut_guides:
                    _draw_a5_cut_guides(painter, fmt, logical_w, logical_h)
                painter.restore()
            return len(indices)
        finally:
            painter.end()

    scale, logical_w, logical_h = _compute_device_draw_box(device, fmt)
    if scale <= 0:
        return 0

    pb = _plan_receipt_pages(
        invoice,
        settings,
        opts,
        logical_w,
        logical_h,
        continuous_thermal=(fmt.key == "THERMAL_80" and isinstance(device, QPdfWriter)),
    )
    total_pages = len(pb.pages)
    indices = _selected_indices(total_pages)
    draw_cut_guides = use_a5_on_a4 or _device_is_larger_than_a5(device, fmt)

    painter = QPainter()
    if not painter.begin(device):
        raise RuntimeError("Could not start painting onto the selected print/PDF device.")
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        for out_idx, page_idx in enumerate(indices):
            if out_idx > 0 and isinstance(device, QPdfWriter):
                device.newPage()
            painter.save()
            painter.scale(scale, scale)
            for op in pb.pages[page_idx]:
                op(painter, page_idx + 1, total_pages)
            if draw_cut_guides:
                _draw_a5_cut_guides(painter, fmt, logical_w, logical_h)
            painter.restore()
    finally:
        painter.end()
    return len(indices)


def render_receipt_preview_images(
    invoice: Invoice,
    settings: dict[str, str],
    options: ReceiptOptions | None = None,
    dpi: int = 160,
) -> list[QImage]:
    """
    Render bill pages directly to HiDPI QImages in memory without touching any printer driver.

    Used by ReceiptPreviewDialog so preview opens instantaneously even if physical printers are offline.
    """
    opts = options or ReceiptOptions.from_settings(settings)
    fmt = get_paper_format(opts.paper_size)
    use_a5_on_a4 = _is_a5_on_a4(opts)
    px_per_mm = dpi / 25.4
    margin_px = fmt.margin_mm * px_per_mm

    if fmt.key == "THERMAL_80":
        probe = _plan_receipt_pages(invoice, settings, opts, fmt.logical_width, 5000.0, continuous_thermal=True)
        content_mm = max(70.0, (probe.max_y_used / fmt.logical_width) * fmt.printable_width_mm + 4.0)
        page_w_px = int(round(fmt.width_mm * px_per_mm))
        page_h_px = int(round((content_mm + 2.0 * fmt.margin_mm) * px_per_mm))
        usable_w_px = max(10.0, page_w_px - 2.0 * margin_px)
        logical_h = probe.max_y_used + 10.0
    elif use_a5_on_a4:
        a4_fmt = PAPER_FORMATS["A4"]
        page_w_px = int(round(a4_fmt.width_mm * px_per_mm))
        page_h_px = int(round(a4_fmt.height_mm * px_per_mm))
        usable_w_px = fmt.printable_width_mm * px_per_mm
        logical_h = fmt.default_logical_height
    else:
        page_w_px = int(round(fmt.width_mm * px_per_mm))
        page_h_px = int(round(fmt.height_mm * px_per_mm))
        usable_w_px = max(10.0, page_w_px - 2.0 * margin_px)
        logical_h = fmt.default_logical_height

    scale = usable_w_px / fmt.logical_width
    pb = _plan_receipt_pages(
        invoice,
        settings,
        opts,
        fmt.logical_width,
        logical_h,
        continuous_thermal=(fmt.key == "THERMAL_80"),
    )

    total_pages = len(pb.pages)
    images: list[QImage] = []
    for page_idx, ops in enumerate(pb.pages):
        img = QImage(page_w_px, page_h_px, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(Qt.GlobalColor.white)
        painter = QPainter(img)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
            painter.translate(margin_px, margin_px)
            painter.scale(scale, scale)
            for op in ops:
                op(painter, page_idx + 1, total_pages)
            if use_a5_on_a4:
                _draw_a5_cut_guides(painter, fmt, fmt.logical_width, logical_h)
        finally:
            painter.end()
        images.append(img)
    return images


def build_receipt_html(
    invoice: Invoice,
    settings: dict[str, str],
    options: ReceiptOptions | None = None,
) -> str:
    """Generate clean printable HTML for a sales invoice (with underlined store name & actual/selling amounts)."""
    opts = options or ReceiptOptions.from_settings(settings)
    store_name = html.escape((settings.get("store_name") or "SS AUTO SPARE PARTS").strip())
    store_addr = html.escape((settings.get("store_address") or "").strip())
    store_phone = html.escape((settings.get("store_phone") or "").strip())
    store_gstin = html.escape((settings.get("store_gstin") or "").strip())
    currency = html.escape((settings.get("currency_symbol") or "₹").strip() or "₹")
    footer = html.escape((settings.get("receipt_footer") or "Thank you!").strip())
    terms = html.escape((settings.get("receipt_terms") or "").strip()) if opts.show_terms else ""
    bill_title = html.escape(opts.bill_title or "TAX INVOICE")
    title_html = (
        f'<br><span style="font-size:8.5pt; font-weight:700; color:#000000;">{bill_title}</span>'
        if opts.show_bill_title and bill_title
        else ""
    )

    rows_html: list[str] = []
    for idx, item in enumerate(invoice.items, start=1):
        part_label = html.escape(item.part_name)
        meta_bits = [b for b in (item.part_number, item.barcode) if b]
        meta_html = (
            f"<br><span style='color:#64748b;font-size:7.5pt;'>{html.escape(' | '.join(meta_bits))}</span>"
            if meta_bits
            else ""
        )
        actual_cell = (
            f"<td align='right' style='padding:5px 3px; border:1px solid #999999; vertical-align:top; white-space:nowrap;'>"
            f"<b>{currency}{item.actual_total:,.2f}</b>"
            f"<br><span style='color:#555555;font-size:7pt;'>@ {currency}{item.unit_mrp:,.2f}</span></td>"
            if opts.show_actual_amount
            else ""
        )
        eff_disc = item.effective_discount_percent
        disc_txt = f"{eff_disc:.1f}%" if eff_disc > 0 else "-"
        rows_html.append(
            f"""
            <tr>
              <td align="center" style="padding:5px 2px; border:1px solid #999999; vertical-align:top;">{idx}</td>
              <td style="padding:5px 4px; border:1px solid #999999; vertical-align:top;"><b>{part_label}</b>{meta_html}</td>
              <td align="right" style="padding:5px 3px; border:1px solid #999999; vertical-align:top; white-space:nowrap;">{item.quantity}</td>
              {actual_cell}
              <td align="right" style="padding:5px 3px; border:1px solid #999999; vertical-align:top; white-space:nowrap;">{disc_txt}</td>
              <td align="right" style="padding:5px 3px; border:1px solid #999999; vertical-align:top; white-space:nowrap;">{currency}{item.unit_price:,.2f}</td>
              <td align="right" style="padding:5px 3px; border:1px solid #999999; vertical-align:top; white-space:nowrap;"><b>{currency}{item.line_total:,.2f}</b></td>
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
    total_qty = sum(i.quantity for i in invoice.items)
    actual_total = invoice.actual_total
    auto_diff, auto_disc_pct, total_saved = _compute_discount_and_savings(
        invoice, include_mrp=opts.show_actual_amount
    )
    words = html.escape(amount_to_words(invoice.grand_total, settings.get("currency_symbol") or "₹"))
    saved_sum_row = (
        f"<tr><td style='padding:3px 0; border-top:1px solid #000000; border-bottom:1px solid #000000; "
        f"font-weight:bold; color:#000000;'>You Saved:</td>"
        f"<td align='right' style='padding:3px 0; border-top:1px solid #000000; border-bottom:1px solid #000000; "
        f"font-weight:bold; color:#000000;'>{currency}{total_saved:,.2f}</td></tr>"
        if total_saved > 0
        else ""
    )
    saved_after_mrp = saved_sum_row if (opts.show_actual_amount and auto_diff > 0 and invoice.discount_amount <= 0) else ""
    saved_after_bill_disc = saved_sum_row if (total_saved > 0 and not saved_after_mrp) else ""

    actual_th = "<th align='right' style='padding:5px 3px; border:1px solid #000000;'>MRP</th>" if opts.show_actual_amount else ""
    actual_foot_td = f"<td align='right' style='padding:5px 3px; border:1px solid #000000;'><b>{currency}{actual_total:,.2f}</b></td>" if opts.show_actual_amount else ""
    disc_foot_td = f"<b>{auto_disc_pct:.1f}%</b>" if (opts.show_actual_amount and auto_disc_pct > 0) else ""
    actual_sum_row = (
        f"<tr><td style='padding:2px 0; color:#000000;'><b>MRP (Total):</b></td>"
        f"<td align='right' style='padding:2px 0; color:#000000;'><b>{currency}{actual_total:,.2f}</b></td></tr>"
        + (
            f"<tr><td style='padding:2px 0; color:#333333;'>Discount ({auto_disc_pct:.1f}%):</td>"
            f"<td align='right' style='padding:2px 0; color:#000000;'>-{currency}{auto_diff:,.2f}</td></tr>"
            if auto_diff > 0
            else ""
        )
        + saved_after_mrp
        if opts.show_actual_amount
        else ""
    )

    bill_disc_html = (
        f"<tr><td style='color:#333333;'>Bill Discount:</td>"
        f"<td align='right'>-{currency}{invoice.discount_amount:,.2f}</td></tr>"
        if invoice.discount_amount > 0
        else ""
    )

    return f"""
    <html>
    <body style="font-family:'Segoe UI', Arial, sans-serif; color:#000000; font-size:8.5pt; margin:0;">
      <table width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse; margin-bottom:6px;">
        <tr>
          <td align="center" style="padding:4px 0 6px 0; border-bottom:1.5px solid #000000;">
            <span style="font-size:14pt; font-weight:800; color:#000000;"><u>{store_name}</u></span>{f"<br><span style='color:#333333; font-size:7.5pt;'>{contact_line}</span>" if contact_line else ""}{title_html}
          </td>
        </tr>
      </table>

      <table width="100%" cellspacing="0" cellpadding="5" style="margin-bottom:8px; font-size:8pt; border-collapse:collapse; border:1px solid #000000;">
        <tr>
          <td width="50%" valign="top" style="border-right:1px solid #999999; line-height:1.45;">
            <b>Invoice No:</b> {html.escape(invoice.invoice_number)}<br>
            <b>Date &amp; Time:</b> {html.escape(invoice.created_at)}<br>
            <b>Payment:</b> {html.escape(invoice.payment_method)}
          </td>
          <td width="50%" valign="top" style="line-height:1.45;">
            <b>Customer:</b> {html.escape(invoice.customer_name)}<br>
            <b>Phone:</b> {html.escape(invoice.customer_phone or '-')}<br>
            <b>Vehicle:</b> {html.escape(invoice.vehicle_info or '-')}
          </td>
        </tr>
      </table>

      <table width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse; margin-bottom:8px; font-size:8pt;">
        <thead>
          <tr>
            <th align="center" style="padding:5px 2px; border:1px solid #000000;">#</th>
            <th align="left" style="padding:5px 4px; border:1px solid #000000;">Part / Item</th>
            <th align="right" style="padding:5px 3px; border:1px solid #000000;">Qty</th>
            {actual_th}
            <th align="right" style="padding:5px 3px; border:1px solid #000000;">Disc %</th>
            <th align="right" style="padding:5px 3px; border:1px solid #000000;">Sell Rate</th>
            <th align="right" style="padding:5px 3px; border:1px solid #000000;">Selling Amt</th>
          </tr>
        </thead>
        <tbody>
          {''.join(rows_html)}
          <tr>
            <td style="padding:5px 2px; border:1px solid #000000;"></td>
            <td style="padding:5px 4px; border:1px solid #000000;"><b>Total ({len(invoice.items)} item(s))</b></td>
            <td align="right" style="padding:5px 3px; border:1px solid #000000;"><b>{total_qty}</b></td>
            {actual_foot_td}
            <td align="right" style="padding:5px 3px; border:1px solid #000000;">{disc_foot_td}</td>
            <td style="padding:5px 3px; border:1px solid #000000;"></td>
            <td align="right" style="padding:5px 3px; border:1px solid #000000;"><b>{currency}{invoice.subtotal:,.2f}</b></td>
          </tr>
        </tbody>
      </table>

      <table width="100%" cellspacing="0" cellpadding="6" style="border-collapse:collapse;">
        <tr>
          <td width="52%" valign="top" style="border:1px solid #000000; font-size:7.5pt; color:#333333;">
            Items: {len(invoice.items)} | Total Qty: {total_qty}<br>
            <b>Amount in Words:</b><br>
            <span style="color:#000000;"><b>{words}</b></span>
            {f"<br><b>Notes:</b> {html.escape(invoice.notes)}" if invoice.notes else ""}
            {f"<br><span style='color:#555555;'>Terms: {terms}</span>" if terms else ""}
          </td>
          <td width="2%"></td>
          <td width="46%" valign="top" style="border:1px solid #000000;">
            <table width="100%" cellspacing="0" cellpadding="2" style="font-size:8.2pt; border-collapse:collapse;">
              {actual_sum_row}
              <tr>
                <td style="color:#333333;">Selling Subtotal:</td>
                <td align="right">{currency}{invoice.subtotal:,.2f}</td>
              </tr>
              {bill_disc_html}
              {saved_after_bill_disc}
              <tr>
                <td style="color:#333333;">Tax ({invoice.tax_percent:.1f}%):</td>
                <td align="right">{currency}{invoice.tax_amount:,.2f}</td>
              </tr>
              <tr style="font-size:9.5pt; font-weight:bold;">
                <td style="padding-top:5px; border-top:1.5px solid #000000;">Grand Total:</td>
                <td align="right" style="padding-top:5px; border-top:1.5px solid #000000; color:#000000;">{currency}{invoice.grand_total:,.2f}</td>
              </tr>
            </table>
          </td>
        </tr>
      </table>

      <hr>
      <div style="text-align:center; color:#333333; font-size:7.5pt;">{footer}</div>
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


def save_receipt_pdf(
    invoice: Invoice,
    settings: dict[str, str],
    pdf_path: Path | str,
    options: ReceiptOptions | None = None,
    paper_size: str | None = None,
) -> Path:
    """
    Export an invoice directly to PDF using QPdfWriter (zero print spooler dependency).

    Never queries system printer drivers, so PDF export is instant even when physical
    printers are offline or disconnected.
    """
    path = Path(pdf_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    opts = options or ReceiptOptions.from_settings(settings)
    if paper_size:
        key = get_paper_format(paper_size).key
        opts = ReceiptOptions(
            paper_size=key,
            bill_title=opts.bill_title,
            show_bill_title=opts.show_bill_title,
            show_actual_amount=opts.show_actual_amount,
            show_terms=opts.show_terms,
            a5_on_a4=(opts.a5_on_a4 if (options is not None and key == "A5") else False),
        )
    writer = QPdfWriter(str(path))
    writer.setTitle(f"Invoice {invoice.invoice_number}")
    writer.setCreator(settings.get("store_name") or "SS AUTO SPARE PARTS")
    paint_receipt_to_device(writer, invoice, settings, opts)
    return path


def print_receipt_to_printer(
    printer: QPrinter,
    invoice: Invoice,
    settings: dict[str, str],
    options: ReceiptOptions | None = None,
    copies: int = 1,
    page_range: tuple[int, int] | None = None,
) -> int:
    """Configure a QPrinter and print the receipt vectorially."""
    opts = options or ReceiptOptions.from_settings(settings)
    printer.setDocName(f"Invoice {invoice.invoice_number}")
    printer.setCopyCount(max(1, int(copies)))
    return paint_receipt_to_device(printer, invoice, settings, opts, page_range=page_range)


def open_printer_preferences_ui(
    printer_name: str,
    printers: list[QPrinterInfo] | None = None,
    parent: QWidget | None = None,
) -> bool:
    """Open Windows driver Printing Preferences for a validated installed printer."""
    pool = printers if printers is not None else list(QPrinterInfo.availablePrinters())
    validated = next((p.printerName() for p in pool if p.printerName() == printer_name), "")
    if not validated:
        QMessageBox.information(
            parent,
            "Printer Not Found",
            "Select an available Windows printer first to open its driver preferences.",
        )
        return False
    if sys.platform != "win32":
        QMessageBox.information(
            parent,
            "Driver Preferences",
            "Windows Printing Preferences is only supported on Windows.",
        )
        return False
    try:
        subprocess.Popen(["rundll32.exe", "printui.dll,PrintUIEntry", "/e", "/n", validated])
        return True
    except Exception as exc:
        QMessageBox.warning(
            parent,
            "Driver Preferences Failed",
            f"Could not open Printing Preferences for '{validated}':\n{exc}",
        )
        return False


def resolve_target_printer(preferred_name: str = "") -> QPrinterInfo | None:
    """Resolve an available Windows printer matching preferred_name, system default, or first available."""
    printers = list(QPrinterInfo.availablePrinters())
    if not printers:
        return None
    wanted = (preferred_name or "").strip()
    if wanted:
        for info in printers:
            if info.printerName() == wanted:
                return info
    default_name = QPrinterInfo.defaultPrinterName()
    if default_name:
        for info in printers:
            if info.printerName() == default_name:
                return info
    return printers[0]


def direct_print_invoice(
    invoice: Invoice,
    settings: dict[str, str],
    printer_name: str = "",
    options: ReceiptOptions | None = None,
    copies: int | None = None,
) -> tuple[str, int]:
    """Print an invoice directly to a local Windows printer and return (printer_name, pages)."""
    chosen_name = (printer_name or settings.get("receipt_default_printer") or "").strip()
    info = resolve_target_printer(chosen_name)
    if info is None:
        raise RuntimeError(
            "No Windows printer is available on this PC. Use 'Save PDF...' or 'Open PDF' instead."
        )
    printer = QPrinter(info, QPrinter.PrinterMode.HighResolution)
    if not printer.isValid():
        raise RuntimeError(f"Printer '{info.printerName()}' is not ready.")
    opts = options or ReceiptOptions.from_settings(settings)
    copy_count = copies if copies is not None else int(settings.get("receipt_default_copies", "1") or 1)
    copy_count = max(1, min(20, int(copy_count)))
    pages = print_receipt_to_printer(printer, invoice, settings, opts, copies=copy_count)
    return info.printerName(), pages


def create_sample_test_invoice(settings: dict[str, str] | None = None) -> Invoice:
    """Build a realistic sample spare-parts invoice for Print Center live preview & test prints."""
    cfg = settings or {}
    try:
        tax_pct = max(0.0, float(cfg.get("tax_percent", "18.0") or 18.0))
    except (TypeError, ValueError):
        tax_pct = 18.0
    items = [
        InvoiceItem(
            id=1,
            invoice_id=1,
            part_id=1,
            barcode="SP-1001",
            part_number="OF-220",
            part_name="Engine Oil Filter",
            quantity=1,
            unit_price=360.0,
            discount_percent=0.0,
            line_total=360.0,
            mrp=430.0,
        ),
        InvoiceItem(
            id=2,
            invoice_id=1,
            part_id=2,
            barcode="SP-2040",
            part_number="BP-88",
            part_name="Front Brake Pad Set",
            quantity=1,
            unit_price=590.0,
            discount_percent=0.0,
            line_total=590.0,
            mrp=680.0,
        ),
    ]
    subtotal = 950.0
    tax_amt = round(subtotal * (tax_pct / 100.0), 2)
    return Invoice(
        id=0,
        invoice_number="TEST-0001",
        customer_name="Test Print Customer",
        customer_phone="9876543210",
        vehicle_info="Sample Vehicle",
        subtotal=subtotal,
        discount_amount=0.0,
        tax_percent=tax_pct,
        tax_amount=tax_amt,
        grand_total=round(subtotal + tax_amt, 2),
        payment_method="Cash",
        notes="Sample bill to verify A5 sizing on A4 paper and footer placement.",
        created_at="Test Print",
        items=items,
    )


class AdvancedPrintDialog(QDialog):
    """
    In-app Print & Driver Setup dialog with live multi-page preview.

    Replaces Windows 11's native QPrintDialog (which displays
    "This app doesn't support print preview" for Win32/Qt apps) while still
    giving direct access to printer selection, page ranges, copies, paper mode,
    and Windows Printing Preferences for Epson/Canon drivers.
    """

    def __init__(
        self,
        invoice: Invoice,
        settings: dict[str, str],
        options: ReceiptOptions,
        printers: list[QPrinterInfo],
        selected_printer_name: str = "",
        copies: int = 1,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.invoice = invoice
        self.settings = dict(settings)
        self.options = options
        self._printers = list(printers) if printers else list(QPrinterInfo.availablePrinters())
        self._selected_printer_name = selected_printer_name
        self._initial_copies = max(1, min(20, int(copies)))
        self._page_images: list[QImage] = []
        self._current_preview_idx = 0

        self.setWindowTitle(f"Print & Setup — {invoice.invoice_number}")
        self.resize(840, 620)
        self.setMinimumSize(680, 500)
        self._build_ui()
        self._render_preview()

    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(12)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        # Left pane: Printer, Paper, Page Range, Copies, Driver Preferences
        left = QFrame()
        left.setStyleSheet("QFrame { background: #FFFFFF; border: 1px solid #E5E7EB; border-radius: 8px; }")
        left_lay = QVBoxLayout(left)
        left_lay.setContentsMargins(14, 14, 14, 14)
        left_lay.setSpacing(12)

        form = QFormLayout()
        form.setVerticalSpacing(10)
        form.setHorizontalSpacing(10)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.printer_combo = QComboBox()
        default_name = QPrinterInfo.defaultPrinterName()
        for info in self._printers:
            name = info.printerName()
            label = f"{name} (Default)" if name == default_name else name
            self.printer_combo.addItem(label, name)
        if not self._printers:
            self.printer_combo.addItem("(No printers detected)", "")
        idx = self.printer_combo.findData(self._selected_printer_name)
        if idx < 0 and default_name:
            idx = self.printer_combo.findData(default_name)
        if idx >= 0:
            self.printer_combo.setCurrentIndex(idx)

        self.driver_prefs_btn = QPushButton("Printer Preferences...")
        self.driver_prefs_btn.setEnabled(bool(self._printers))
        self.driver_prefs_btn.setToolTip(
            "Open the Windows driver Printing Preferences (quality, tray, grayscale) for this printer"
        )
        self.driver_prefs_btn.clicked.connect(
            lambda: open_printer_preferences_ui(
                str(self.printer_combo.currentData() or ""),
                self._printers,
                self,
            )
        )

        self.paper_combo = QComboBox()
        for key, fmt in PAPER_FORMATS.items():
            self.paper_combo.addItem(fmt.label, key)
        p_idx = self.paper_combo.findData(self.options.paper_size)
        if p_idx >= 0:
            self.paper_combo.setCurrentIndex(p_idx)
        self.paper_combo.currentIndexChanged.connect(self._on_controls_changed)

        self.a5_on_a4_cb = QCheckBox("Keep A5 size on A4 sheet")
        self.a5_on_a4_cb.setChecked(self.options.a5_on_a4)
        self.a5_on_a4_cb.setEnabled(self.options.paper_size == "A5")
        self.a5_on_a4_cb.toggled.connect(self._on_controls_changed)

        self.copies_spin = QSpinBox()
        self.copies_spin.setRange(1, 20)
        self.copies_spin.setValue(self._initial_copies)
        self.copies_spin.setFixedWidth(80)

        self.all_pages_radio = QRadioButton("All pages")
        self.all_pages_radio.setChecked(True)
        self.range_pages_radio = QRadioButton("Pages:")
        self.from_page_spin = QSpinBox()
        self.to_page_spin = QSpinBox()
        for sp in (self.from_page_spin, self.to_page_spin):
            sp.setRange(1, 1)
            sp.setEnabled(False)
            sp.setFixedWidth(60)
        self.range_pages_radio.toggled.connect(self._on_range_toggled)
        self.from_page_spin.valueChanged.connect(self._on_from_page_changed)
        self.to_page_spin.valueChanged.connect(self._on_to_page_changed)

        range_row = QHBoxLayout()
        range_row.setSpacing(6)
        range_row.addWidget(self.range_pages_radio)
        range_row.addWidget(self.from_page_spin)
        range_row.addWidget(QLabel("to"))
        range_row.addWidget(self.to_page_spin)
        range_row.addStretch()

        form.addRow("Printer:", self.printer_combo)
        form.addRow("", self.driver_prefs_btn)
        form.addRow("Bill Format:", self.paper_combo)
        form.addRow("", self.a5_on_a4_cb)
        form.addRow("Copies:", self.copies_spin)
        form.addRow("Pages:", self.all_pages_radio)
        form.addRow("", range_row)
        left_lay.addLayout(form)
        left_lay.addStretch()

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.print_btn = QPushButton("Print")
        self.print_btn.setProperty("variant", "success")
        self.print_btn.setEnabled(bool(self._printers))
        self.print_btn.clicked.connect(self.accept)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(self.print_btn, 1)
        btn_row.addWidget(cancel_btn)
        left_lay.addLayout(btn_row)

        # Right pane: Live Working Print Preview
        right = QFrame()
        right.setStyleSheet("QFrame { background: #FFFFFF; border: 1px solid #E5E7EB; border-radius: 8px; }")
        right_lay = QVBoxLayout(right)
        right_lay.setContentsMargins(10, 10, 10, 10)
        right_lay.setSpacing(8)

        nav_row = QHBoxLayout()
        nav_row.setSpacing(8)
        self.prev_page_btn = QPushButton("<")
        self.prev_page_btn.setFixedWidth(32)
        self.prev_page_btn.clicked.connect(lambda: self._step_page(-1))
        self.preview_page_lbl = QLabel("Page 1 of 1")
        self.preview_page_lbl.setStyleSheet("font-weight: 600; color: #334155;")
        self.next_page_btn = QPushButton(">")
        self.next_page_btn.setFixedWidth(32)
        self.next_page_btn.clicked.connect(lambda: self._step_page(1))
        nav_row.addStretch()
        nav_row.addWidget(self.prev_page_btn)
        nav_row.addWidget(self.preview_page_lbl)
        nav_row.addWidget(self.next_page_btn)
        nav_row.addStretch()
        right_lay.addLayout(nav_row)

        self.preview_scroll = QScrollArea()
        self.preview_scroll.setWidgetResizable(True)
        self.preview_scroll.setStyleSheet(
            "QScrollArea { background-color: #CBD5E1; border: 1px solid #94A3B8; border-radius: 6px; }"
        )
        self.preview_canvas = QWidget()
        self.preview_canvas.setStyleSheet("background-color: #CBD5E1;")
        canvas_lay = QVBoxLayout(self.preview_canvas)
        canvas_lay.setContentsMargins(12, 12, 12, 12)
        canvas_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_img_lbl = QLabel()
        self.preview_img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_img_lbl.setStyleSheet("background: #FFFFFF; border: 1px solid #94A3B8;")
        canvas_lay.addWidget(self.preview_img_lbl)
        self.preview_scroll.setWidget(self.preview_canvas)
        right_lay.addWidget(self.preview_scroll, 1)

        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 3)
        root.addWidget(splitter)

    def current_options(self) -> ReceiptOptions:
        return ReceiptOptions(
            paper_size=str(self.paper_combo.currentData() or "A5"),
            bill_title=self.options.bill_title,
            show_bill_title=self.options.show_bill_title,
            show_actual_amount=self.options.show_actual_amount,
            show_terms=self.options.show_terms,
            a5_on_a4=self.a5_on_a4_cb.isChecked(),
        )

    def selected_printer_name(self) -> str:
        return str(self.printer_combo.currentData() or "").strip()

    def selected_page_range(self) -> tuple[int, int] | None:
        if self.all_pages_radio.isChecked():
            return None
        return (self.from_page_spin.value(), self.to_page_spin.value())

    def _on_controls_changed(self) -> None:
        self.a5_on_a4_cb.setEnabled(str(self.paper_combo.currentData() or "A5") == "A5")
        self._render_preview()

    def _on_range_toggled(self, checked: bool) -> None:
        self.from_page_spin.setEnabled(checked)
        self.to_page_spin.setEnabled(checked)

    def _on_from_page_changed(self, val: int) -> None:
        if val > self.to_page_spin.value():
            self.to_page_spin.setValue(val)
        self._current_preview_idx = max(0, val - 1)
        self._update_preview_pixmap()

    def _on_to_page_changed(self, val: int) -> None:
        if val < self.from_page_spin.value():
            self.from_page_spin.setValue(val)

    def _step_page(self, delta: int) -> None:
        if not self._page_images:
            return
        self._current_preview_idx = max(0, min(len(self._page_images) - 1, self._current_preview_idx + delta))
        self._update_preview_pixmap()

    def _render_preview(self) -> None:
        opts = self.current_options()
        self._page_images = render_receipt_preview_images(
            self.invoice,
            self.settings,
            opts,
            dpi=160,
        )
        total = max(1, len(self._page_images))
        prev_to = self.to_page_spin.value()
        for sp in (self.from_page_spin, self.to_page_spin):
            sp.blockSignals(True)
            sp.setRange(1, total)
            sp.blockSignals(False)
        self.from_page_spin.setValue(min(self.from_page_spin.value(), total))
        self.to_page_spin.setValue(total if prev_to <= 1 or prev_to > total else prev_to)
        self._current_preview_idx = min(self._current_preview_idx, total - 1)
        self._update_preview_pixmap()

    def _update_preview_pixmap(self) -> None:
        total = len(self._page_images)
        if total == 0:
            self.preview_img_lbl.clear()
            self.preview_page_lbl.setText("Page 0 of 0")
            self.prev_page_btn.setEnabled(False)
            self.next_page_btn.setEnabled(False)
            return
        idx = max(0, min(total - 1, self._current_preview_idx))
        img = self._page_images[idx]
        avail_w = max(280, self.preview_scroll.viewport().width() - 32)
        target_w = min(avail_w, 380 if self.current_options().paper_size == "THERMAL_80" else 460)
        pix = QPixmap.fromImage(img).scaledToWidth(
            target_w, Qt.TransformationMode.SmoothTransformation
        )
        self.preview_img_lbl.setPixmap(pix)
        self.preview_img_lbl.setFixedSize(pix.size())
        self.preview_page_lbl.setText(f"Page {idx + 1} of {total}")
        self.prev_page_btn.setEnabled(idx > 0)
        self.next_page_btn.setEnabled(idx + 1 < total)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._update_preview_pixmap()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_preview_pixmap()

    def closeEvent(self, event) -> None:
        self.preview_img_lbl.clear()
        self._page_images.clear()
        self._printers.clear()
        super().closeEvent(event)


class ReceiptPreviewDialog(QDialog):
    """
    Standalone Print Preview & Printing window for SS AUTO SPARE PARTS.

    Renders pages in-memory via QPainter (instantaneous, zero driver freeze), allows
    selecting Windows printer, paper size (A5 / A4 / 80mm Thermal), bill title toggle/text,
    copies, MRP visibility, and offers Direct Print, System Print Dialog,
    Save PDF, and Open PDF.
    """

    def __init__(
        self,
        invoice: Invoice,
        settings: dict[str, str],
        parent: QWidget | None = None,
        on_preferences_changed: Callable[[dict[str, str]], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.invoice = invoice
        self.settings = dict(settings)
        self.on_preferences_changed = on_preferences_changed
        self.options = ReceiptOptions.from_settings(self.settings)

        self._zoom = 1.0
        self._fit_width = True
        self._page_images: list[QImage] = []
        self._page_labels: list[QLabel] = []
        self._printers: list[QPrinterInfo] = []

        self.setWindowTitle(f"Bill Preview & Print — {invoice.invoice_number}")
        self.resize(980, 740)
        self.setMinimumSize(780, 560)
        self._build_ui()
        self._populate_printers()
        self._render_preview()

        QShortcut(QKeySequence("Ctrl+P"), self, activated=self._on_direct_print)
        QShortcut(QKeySequence("Ctrl+S"), self, activated=self._on_save_pdf)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)

        # Row 1: Printer, Paper Size, Bill Title, Copies & Actions
        top_bar = QFrame()
        top_bar.setStyleSheet(
            "QFrame { background: #FFFFFF; border: 1px solid #E5E7EB; border-radius: 8px; }"
        )
        tb_layout = QVBoxLayout(top_bar)
        tb_layout.setContentsMargins(10, 8, 10, 8)
        tb_layout.setSpacing(8)

        row1 = QHBoxLayout()
        row1.setSpacing(8)

        row1.addWidget(QLabel("Printer:"))
        self.printer_combo = QComboBox()
        self.printer_combo.setMinimumWidth(210)
        row1.addWidget(self.printer_combo, 1)

        row1.addWidget(QLabel("Paper:"))
        self.paper_combo = QComboBox()
        for key, fmt in PAPER_FORMATS.items():
            self.paper_combo.addItem(fmt.label, key)
        idx_p = self.paper_combo.findData(self.options.paper_size)
        if idx_p >= 0:
            self.paper_combo.setCurrentIndex(idx_p)
        self.paper_combo.currentIndexChanged.connect(self._on_option_changed)
        row1.addWidget(self.paper_combo)

        row1.addWidget(QLabel("Copies:"))
        self.copies_spin = QSpinBox()
        self.copies_spin.setRange(1, 20)
        try:
            default_copies = int(self.settings.get("receipt_default_copies", "1") or 1)
        except (TypeError, ValueError):
            default_copies = 1
        self.copies_spin.setValue(max(1, min(20, default_copies)))
        self.copies_spin.setFixedWidth(64)
        row1.addWidget(self.copies_spin)

        self.print_btn = QPushButton("Print Now")
        self.print_btn.setProperty("variant", "success")
        self.print_btn.setToolTip("Print directly to the selected printer (Ctrl+P)")
        self.print_btn.clicked.connect(self._on_direct_print)
        row1.addWidget(self.print_btn)

        self.sys_print_btn = QPushButton("System Print...")
        self.sys_print_btn.setProperty("variant", "primary")
        self.sys_print_btn.setToolTip("Open Windows Print Dialog for driver/tray options")
        self.sys_print_btn.clicked.connect(self._on_system_print)
        row1.addWidget(self.sys_print_btn)

        self.save_pdf_btn = QPushButton("Save PDF...")
        self.save_pdf_btn.setToolTip("Export crisp vector PDF (Ctrl+S)")
        self.save_pdf_btn.clicked.connect(self._on_save_pdf)
        row1.addWidget(self.save_pdf_btn)

        self.open_pdf_btn = QPushButton("Open PDF")
        self.open_pdf_btn.setToolTip("Open in default PDF viewer / browser")
        self.open_pdf_btn.clicked.connect(self._on_open_pdf)
        row1.addWidget(self.open_pdf_btn)

        tb_layout.addLayout(row1)

        # Row 2: Format toggles & zoom
        row2 = QHBoxLayout()
        row2.setSpacing(10)

        self.show_title_cb = QCheckBox("Show Tax Invoice / Title")
        self.show_title_cb.setToolTip(
            "Show or hide the bill header title (e.g. TAX INVOICE) under the store name"
        )
        self.show_title_cb.setChecked(self.options.show_bill_title)
        self.show_title_cb.toggled.connect(self._on_option_changed)
        row2.addWidget(self.show_title_cb)

        row2.addWidget(QLabel("Title:"))
        self.title_combo = QComboBox()
        self.title_combo.setEditable(True)
        for t in ("TAX INVOICE", "CASH MEMO", "RETAIL BILL", "ESTIMATE"):
            self.title_combo.addItem(t)
        self.title_combo.setCurrentText(self.options.bill_title)
        self.title_combo.setEnabled(self.options.show_bill_title)
        self.title_combo.setMinimumWidth(135)
        self.title_combo.currentTextChanged.connect(self._on_option_changed)
        row2.addWidget(self.title_combo)

        self.show_actual_cb = QCheckBox("Show MRP")
        self.show_actual_cb.setChecked(self.options.show_actual_amount)
        self.show_actual_cb.toggled.connect(self._on_option_changed)
        row2.addWidget(self.show_actual_cb)

        self.a5_on_a4_cb = QCheckBox("Keep A5 size on A4 sheet")
        self.a5_on_a4_cb.setToolTip(
            "When printing on A4 paper, places the A5 bill (148 x 210 mm) in the top-left of an A4 sheet "
            "instead of stretching across the whole paper. Uncheck only when loading cut A5 sheets."
        )
        self.a5_on_a4_cb.setChecked(self.options.a5_on_a4)
        self.a5_on_a4_cb.setEnabled(self.options.paper_size == "A5")
        self.a5_on_a4_cb.toggled.connect(self._on_option_changed)
        row2.addWidget(self.a5_on_a4_cb)

        row2.addStretch()

        self.page_info_lbl = QLabel("Page 1 of 1")
        self.page_info_lbl.setStyleSheet("color: #475569; font-weight: 600;")
        row2.addWidget(self.page_info_lbl)

        zoom_out_btn = QPushButton("-")
        zoom_out_btn.setFixedWidth(34)
        zoom_out_btn.clicked.connect(lambda: self._adjust_zoom(-0.15))
        fit_btn = QPushButton("Fit")
        fit_btn.clicked.connect(self._set_fit_width)
        actual_zoom_btn = QPushButton("100%")
        actual_zoom_btn.clicked.connect(lambda: self._set_zoom(1.0))
        zoom_in_btn = QPushButton("+")
        zoom_in_btn.setFixedWidth(34)
        zoom_in_btn.clicked.connect(lambda: self._adjust_zoom(0.15))
        self.zoom_lbl = QLabel("Fit")
        self.zoom_lbl.setMinimumWidth(48)
        self.zoom_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.zoom_lbl.setStyleSheet("color: #374151; font-weight: 600;")

        for w in (zoom_out_btn, fit_btn, actual_zoom_btn, zoom_in_btn, self.zoom_lbl):
            row2.addWidget(w)

        tb_layout.addLayout(row2)
        root.addWidget(top_bar)

        # Scrollable desk canvas showing rendered white pages
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setStyleSheet(
            "QScrollArea { background-color: #CBD5E1; border: 1px solid #94A3B8; border-radius: 8px; }"
        )
        self.canvas = QWidget()
        self.canvas.setStyleSheet("background-color: #CBD5E1;")
        self.canvas_layout = QVBoxLayout(self.canvas)
        self.canvas_layout.setContentsMargins(20, 20, 20, 20)
        self.canvas_layout.setSpacing(18)
        self.canvas_layout.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self.scroll_area.setWidget(self.canvas)
        root.addWidget(self.scroll_area, 1)

        # Bottom status + Close
        bottom_row = QHBoxLayout()
        self.status_lbl = QLabel("Ready to print or export PDF.")
        self.status_lbl.setStyleSheet("color: #475569; font-size: 12px;")
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        bottom_row.addWidget(self.status_lbl, 1)
        bottom_row.addWidget(close_btn)
        root.addLayout(bottom_row)

    def _populate_printers(self) -> None:
        self.printer_combo.clear()
        self._printers = list(QPrinterInfo.availablePrinters())
        if not self._printers:
            self.printer_combo.addItem("(No printers detected — Save/Open PDF available)", "")
            self.print_btn.setEnabled(False)
            return

        default_name = QPrinterInfo.defaultPrinterName()
        saved_name = (self.settings.get("receipt_default_printer") or "").strip()
        for info in self._printers:
            name = info.printerName()
            label = f"{name} (Default)" if name == default_name else name
            self.printer_combo.addItem(label, name)

        idx = self.printer_combo.findData(saved_name) if saved_name else -1
        if idx < 0 and default_name:
            idx = self.printer_combo.findData(default_name)
        if idx >= 0:
            self.printer_combo.setCurrentIndex(idx)

    def _current_options(self) -> ReceiptOptions:
        paper = str(self.paper_combo.currentData() or "A5")
        title = self.title_combo.currentText().strip() or "TAX INVOICE"
        return ReceiptOptions(
            paper_size=paper,
            bill_title=title,
            show_bill_title=self.show_title_cb.isChecked(),
            show_actual_amount=self.show_actual_cb.isChecked(),
            show_terms=True,
            a5_on_a4=self.a5_on_a4_cb.isChecked(),
        )

    def _on_option_changed(self) -> None:
        self.title_combo.setEnabled(self.show_title_cb.isChecked())
        self.a5_on_a4_cb.setEnabled(str(self.paper_combo.currentData() or "A5") == "A5")
        self.options = self._current_options()
        self._render_preview()

    def _render_preview(self) -> None:
        self.options = self._current_options()
        self._page_images = render_receipt_preview_images(
            self.invoice,
            self.settings,
            self.options,
            dpi=220,
        )

        while self.canvas_layout.count():
            item = self.canvas_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._page_labels.clear()

        for img in self._page_images:
            lbl = QLabel()
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setStyleSheet(
                "background: #FFFFFF; border: 1px solid #94A3B8;"
            )
            self._page_labels.append(lbl)
            self.canvas_layout.addWidget(lbl, 0, Qt.AlignmentFlag.AlignHCenter)

        self.page_info_lbl.setText(f"Pages: {len(self._page_images)}")
        self._apply_zoom_to_labels()

    def _apply_zoom_to_labels(self) -> None:
        if not self._page_images or not self._page_labels:
            return
        viewport_w = max(360, self.scroll_area.viewport().width() - 56)
        for img, lbl in zip(self._page_images, self._page_labels):
            if self._fit_width:
                target_w = min(viewport_w, max(280, int(img.width() * 0.64)))
                if self.options.paper_size == "THERMAL_80":
                    target_w = min(viewport_w, 420)
                pix = QPixmap.fromImage(img).scaledToWidth(
                    target_w, Qt.TransformationMode.SmoothTransformation
                )
            else:
                target_w = max(180, int(img.width() * 0.47 * self._zoom))
                pix = QPixmap.fromImage(img).scaledToWidth(
                    target_w, Qt.TransformationMode.SmoothTransformation
                )
            lbl.setPixmap(pix)
            lbl.setFixedSize(pix.size())
        self.zoom_lbl.setText("Fit" if self._fit_width else f"{int(round(self._zoom * 100))}%")

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._fit_width:
            self._apply_zoom_to_labels()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._fit_width:
            self._apply_zoom_to_labels()

    def closeEvent(self, event) -> None:
        for lbl in self._page_labels:
            lbl.clear()
        self._page_labels.clear()
        self._page_images.clear()
        self._printers.clear()
        super().closeEvent(event)

    def _set_fit_width(self) -> None:
        self._fit_width = True
        self._apply_zoom_to_labels()

    def _set_zoom(self, zoom: float) -> None:
        self._fit_width = False
        self._zoom = max(0.4, min(2.4, zoom))
        self._apply_zoom_to_labels()

    def _adjust_zoom(self, delta: float) -> None:
        if self._fit_width:
            self._zoom = 1.0
        self._set_zoom(self._zoom + delta)

    def _persist_preferences(self) -> None:
        if self.on_preferences_changed is None:
            return
        updates = {
            "receipt_paper_size": self.options.paper_size,
            "receipt_a5_on_a4": "1" if self.options.a5_on_a4 else "0",
            "receipt_bill_title": self.options.bill_title,
            "receipt_show_bill_title": "1" if self.options.show_bill_title else "0",
            "receipt_show_actual_amount": "1" if self.options.show_actual_amount else "0",
            "receipt_default_printer": str(self.printer_combo.currentData() or ""),
            "receipt_default_copies": str(self.copies_spin.value()),
        }
        self.on_preferences_changed(updates)

    def _selected_printer_info(self) -> QPrinterInfo | None:
        chosen = str(self.printer_combo.currentData() or "").strip()
        for info in self._printers:
            if info.printerName() == chosen:
                return info
        return self._printers[0] if self._printers else None

    def _on_direct_print(self) -> None:
        info = self._selected_printer_info()
        if info is None:
            QMessageBox.information(
                self,
                "No Printer Available",
                "No Windows printer is available. Use 'Save PDF...' or 'Open PDF' instead.",
            )
            return
        self.options = self._current_options()
        self._persist_preferences()
        self.print_btn.setEnabled(False)
        self.status_lbl.setText(f"Sending bill to {info.printerName()}...")
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        QApplication.processEvents()
        try:
            printer = QPrinter(info, QPrinter.PrinterMode.HighResolution)
            if not printer.isValid():
                raise RuntimeError(f"Printer '{info.printerName()}' is not ready.")
            pages = print_receipt_to_printer(
                printer,
                self.invoice,
                self.settings,
                self.options,
                copies=self.copies_spin.value(),
            )
            self.status_lbl.setText(
                f"Printed {pages} page(s) ({self.copies_spin.value()} copy/copies) to {info.printerName()}."
            )
            QMessageBox.information(
                self,
                "Print Sent",
                f"Invoice {self.invoice.invoice_number} sent to:\n{info.printerName()}",
            )
        except Exception as exc:
            self.status_lbl.setText(f"Print failed: {exc}")
            QMessageBox.warning(
                self,
                "Print Error",
                f"Could not print to '{info.printerName()}':\n{exc}\n\n"
                "Tip: You can click 'Open PDF' or 'Save PDF...' to print from your PDF viewer.",
            )
        finally:
            QApplication.restoreOverrideCursor()
            self.print_btn.setEnabled(True)

    def _on_system_print(self) -> None:
        info = self._selected_printer_info()
        self.options = self._current_options()
        self._persist_preferences()
        dlg = AdvancedPrintDialog(
            invoice=self.invoice,
            settings=self.settings,
            options=self.options,
            printers=self._printers,
            selected_printer_name=info.printerName() if info is not None else "",
            copies=self.copies_spin.value(),
            parent=self,
        )
        try:
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            chosen_name = dlg.selected_printer_name()
            new_opts = dlg.current_options()
            chosen_copies = dlg.copies_spin.value()
            page_range = dlg.selected_page_range()
        finally:
            dlg.deleteLater()

        # Sync any adjusted options back to ReceiptPreviewDialog
        p_idx = self.paper_combo.findData(new_opts.paper_size)
        if p_idx >= 0:
            self.paper_combo.blockSignals(True)
            self.paper_combo.setCurrentIndex(p_idx)
            self.paper_combo.blockSignals(False)
        self.a5_on_a4_cb.blockSignals(True)
        self.a5_on_a4_cb.setChecked(new_opts.a5_on_a4)
        self.a5_on_a4_cb.setEnabled(new_opts.paper_size == "A5")
        self.a5_on_a4_cb.blockSignals(False)
        pr_idx = self.printer_combo.findData(chosen_name)
        if pr_idx >= 0:
            self.printer_combo.setCurrentIndex(pr_idx)
        self.copies_spin.setValue(chosen_copies)
        self.options = self._current_options()
        self._persist_preferences()
        self._render_preview()

        target_info = resolve_target_printer(chosen_name)
        if target_info is None:
            QMessageBox.information(
                self,
                "No Printer Available",
                "No Windows printer is available. Use 'Save PDF...' or 'Open PDF' instead.",
            )
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        QApplication.processEvents()
        try:
            printer = QPrinter(target_info, QPrinter.PrinterMode.HighResolution)
            if not printer.isValid():
                raise RuntimeError(f"Printer '{target_info.printerName()}' is not ready.")
            pages = print_receipt_to_printer(
                printer,
                self.invoice,
                self.settings,
                self.options,
                copies=chosen_copies,
                page_range=page_range,
            )
            self.status_lbl.setText(
                f"Printed {pages} page(s) ({chosen_copies} copy/copies) to {target_info.printerName()}."
            )
            QMessageBox.information(
                self,
                "Print Sent",
                f"Invoice {self.invoice.invoice_number} sent to:\n{target_info.printerName()}",
            )
        except Exception as exc:
            QMessageBox.warning(self, "Print Error", f"Printing failed:\n{exc}")
        finally:
            QApplication.restoreOverrideCursor()

    def _on_save_pdf(self) -> None:
        self.options = self._current_options()
        self._persist_preferences()
        EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
        safe_inv = safe_filename_part(self.invoice.invoice_number)
        default_name = str(EXPORTS_DIR / f"{safe_inv}_{self.options.paper_size}.pdf")
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "Save Bill as PDF",
            default_name,
            "PDF Files (*.pdf)",
        )
        if not file_path:
            return
        try:
            save_receipt_pdf(self.invoice, self.settings, file_path, options=self.options)
        except Exception as exc:
            self.status_lbl.setText(f"Could not save PDF: {exc}")
            QMessageBox.warning(
                self,
                "PDF Export Failed",
                f"Could not save bill PDF to:\n{file_path}\n\n"
                f"Error: {exc}\nIf the file is currently open in a PDF viewer, close it or choose another filename.",
            )
            return
        self.status_lbl.setText(f"Saved PDF: {file_path}")
        QMessageBox.information(self, "PDF Saved", f"Bill PDF saved to:\n{file_path}")

    def _on_open_pdf(self) -> None:
        self.options = self._current_options()
        self._persist_preferences()
        tmp_dir = Path(tempfile.gettempdir()) / "ss_auto_spare_parts_bills"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        safe_inv = safe_filename_part(self.invoice.invoice_number)
        pdf_path = tmp_dir / f"{safe_inv}_{self.options.paper_size}.pdf"
        try:
            save_receipt_pdf(self.invoice, self.settings, pdf_path, options=self.options)
        except Exception:
            # If the previous preview PDF is locked by a viewer, fall back to a fresh unique filename
            pdf_path = tmp_dir / f"{safe_inv}_{self.options.paper_size}_{uuid.uuid4().hex[:6]}.pdf"
            try:
                save_receipt_pdf(self.invoice, self.settings, pdf_path, options=self.options)
            except Exception as exc:
                self.status_lbl.setText(f"Could not open PDF: {exc}")
                QMessageBox.warning(self, "Open PDF Failed", f"Could not generate preview PDF:\n{exc}")
                return
        self.status_lbl.setText(f"Opened PDF: {pdf_path}")
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(pdf_path)))


def show_receipt_preview(
    parent: QWidget,
    invoice: Invoice,
    settings: dict[str, str],
    on_preferences_changed: Callable[[dict[str, str]], None] | None = None,
) -> None:
    """Open the standalone Bill Preview & Print window for an invoice."""
    dialog = ReceiptPreviewDialog(
        invoice=invoice,
        settings=settings,
        parent=parent,
        on_preferences_changed=on_preferences_changed,
    )
    try:
        dialog.exec()
    finally:
        dialog.deleteLater()
