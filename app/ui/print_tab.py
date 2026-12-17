"""Dedicated Print Center tab for per-PC printer setup, A5-on-A4 layout, test prints, and quick reprints."""

from __future__ import annotations

from pathlib import Path
import tempfile
import uuid

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QImage, QPixmap
from PySide6.QtPrintSupport import QPrinterInfo
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.config import EXPORTS_DIR
from app.database import DatabaseManager
from app.models import Invoice
from app.receipt_printer import (
    PAPER_FORMATS,
    ReceiptOptions,
    create_sample_test_invoice,
    direct_print_invoice,
    render_receipt_preview_images,
    safe_filename_part,
    save_receipt_pdf,
    show_receipt_preview,
)
from app.ui.theme import ThemeSpec, get_active_theme
from app.ui.widgets import SectionCard

CHECKOUT_PRINT_MODES: tuple[tuple[str, str], ...] = (
    ("ask", "Ask to open Print Preview after sale"),
    ("preview", "Always open Print Preview automatically"),
    ("direct", "Instant Direct Print to this PC's printer"),
    ("none", "Save sale only (no print prompt)"),
)


class PrintTab(QWidget):
    """Dedicated printing hub with local printer setup, live A5-on-A4 preview, test print, and reprint queue."""

    print_settings_saved = Signal()

    def __init__(
        self,
        db: DatabaseManager,
        parent: QWidget | None = None,
        known_printers: list[QPrinterInfo] | None = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self._settings_snapshot: dict[str, str] = {}
        self._invoices_cache: list[Invoice] = []
        self._selected_preview_invoice: Invoice | None = None
        self._preview_images: list[QImage] = []
        self._preview_labels: list[QLabel] = []
        self._loading_ui = False
        self._known_printers: list[QPrinterInfo] = list(known_printers) if known_printers is not None else []
        self._has_probed_printers = known_printers is not None
        self._default_printer_name = ""

        self._build_ui()
        self.load_settings(refresh_hardware=(known_printers is None))
        self.refresh_invoices()

    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(14)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        # ---- Left Column: Per-PC Printer & Paper Setup ----
        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setFrameShape(QFrame.Shape.NoFrame)
        left_container = QWidget()
        left_layout = QVBoxLayout(left_container)
        left_layout.setContentsMargins(0, 0, 6, 8)
        left_layout.setSpacing(12)

        printer_card = SectionCard(
            "This PC Printer Profile",
            "Saved only on this computer so each PC keeps its own printer (e.g. Epson L3150 vs Canon G670)",
        )
        refresh_hw_btn = QPushButton("Refresh Printers")
        refresh_hw_btn.clicked.connect(self._on_refresh_printers_clicked)
        printer_card.add_header_widget(refresh_hw_btn)

        printer_form = QFormLayout()
        printer_form.setVerticalSpacing(10)
        printer_form.setHorizontalSpacing(14)
        printer_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.printer_combo = QComboBox()
        self.printer_combo.currentIndexChanged.connect(self._update_printer_status_label)
        self.printer_status_lbl = QLabel()
        self.printer_status_lbl.setWordWrap(True)
        self.printer_status_lbl.setProperty("textRole", "muted")
        self.printer_status_lbl.setStyleSheet("font-size: 11.5px;")

        printer_form.addRow("Printer on this PC:", self.printer_combo)
        printer_form.addRow("Status:", self.printer_status_lbl)
        printer_card.body_layout.addLayout(printer_form)
        left_layout.addWidget(printer_card)

        format_card = SectionCard(
            "Bill Size, A4 Sheet Fit && Checkout",
            "Configure A5 sizing on A4 trays and what happens after Checkout",
        )
        self.save_btn = QPushButton("Save Print Setup")
        self.save_btn.setProperty("variant", "primary")
        self.save_btn.clicked.connect(self.save_settings)
        format_card.add_header_widget(self.save_btn)

        fmt_form = QFormLayout()
        fmt_form.setVerticalSpacing(10)
        fmt_form.setHorizontalSpacing(14)
        fmt_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.paper_size_combo = QComboBox()
        for key, fmt in PAPER_FORMATS.items():
            self.paper_size_combo.addItem(fmt.label, key)
        self.paper_size_combo.currentIndexChanged.connect(self._on_preview_option_changed)

        self.a5_on_a4_cb = QCheckBox(
            "Tray has A4 paper — keep A5 bill size on A4 sheet (do not stretch)"
        )
        self.a5_on_a4_cb.setToolTip(
            "Recommended when printing onto regular A4 sheets (Epson L3150 / Canon G670): "
            "locks the bill to A5 size (148 x 210 mm) in the top-left of A4 with cut guides."
        )
        self.a5_on_a4_cb.toggled.connect(self._on_preview_option_changed)

        self.checkout_mode_combo = QComboBox()
        for mode_key, mode_label in CHECKOUT_PRINT_MODES:
            self.checkout_mode_combo.addItem(mode_label, mode_key)

        self.copies_spin = QSpinBox()
        self.copies_spin.setRange(1, 20)
        self.copies_spin.setFixedWidth(84)

        self.show_title_cb = QCheckBox("Show bill header title (e.g. TAX INVOICE)")
        self.show_title_cb.toggled.connect(self._on_preview_option_changed)

        self.bill_title_edit = QLineEdit()
        self.bill_title_edit.setPlaceholderText("e.g. TAX INVOICE, CASH MEMO, RETAIL BILL")
        self.bill_title_edit.textChanged.connect(self._on_preview_option_changed)

        self.show_actual_cb = QCheckBox("Show MRP, Discount % && You Saved on bill")
        self.show_actual_cb.toggled.connect(self._on_preview_option_changed)

        fmt_form.addRow("Bill Format:", self.paper_size_combo)
        fmt_form.addRow("", self.a5_on_a4_cb)
        fmt_form.addRow("After Sale Checkout:", self.checkout_mode_combo)
        fmt_form.addRow("Default Copies:", self.copies_spin)
        fmt_form.addRow(self.show_title_cb)
        fmt_form.addRow("Bill Title:", self.bill_title_edit)
        fmt_form.addRow(self.show_actual_cb)
        format_card.body_layout.addLayout(fmt_form)

        test_row = QHBoxLayout()
        test_row.setSpacing(8)
        self.test_print_btn = QPushButton("Print Test Bill Now")
        self.test_print_btn.setProperty("variant", "success")
        self.test_print_btn.setToolTip("Prints the sample bill straight to this PC's printer to verify sizing")
        self.test_print_btn.clicked.connect(self._on_test_print)
        self.test_pdf_btn = QPushButton("Save Test PDF...")
        self.test_pdf_btn.clicked.connect(self._on_save_test_pdf)
        test_row.addWidget(self.test_print_btn)
        test_row.addWidget(self.test_pdf_btn)
        test_row.addStretch()
        format_card.body_layout.addLayout(test_row)

        left_layout.addWidget(format_card)
        left_layout.addStretch()
        left_scroll.setWidget(left_container)

        # ---- Right Column: Live Preview + Quick Print & Reprint Queue ----
        right_splitter = QSplitter(Qt.Orientation.Vertical)
        right_splitter.setChildrenCollapsible(False)

        preview_card = SectionCard(
            "Live Bill Layout Preview",
            "Updates immediately so you can verify A5-on-A4 placement and thank-you footer position",
        )
        self.preview_source_lbl = QLabel("Showing: Sample Test Bill")
        self.preview_source_lbl.setProperty("textRole", "muted")
        self.preview_source_lbl.setStyleSheet("font-size: 11.5px; font-weight: 600;")
        self.reset_sample_btn = QPushButton("Show Sample Bill")
        self.reset_sample_btn.setVisible(False)
        self.reset_sample_btn.clicked.connect(self._show_sample_preview)
        preview_card.add_header_widget(self.preview_source_lbl)
        preview_card.add_header_widget(self.reset_sample_btn)

        self.preview_scroll = QScrollArea()
        self.preview_scroll.setWidgetResizable(True)
        self.preview_scroll.setStyleSheet(
            "QScrollArea { background-color: #CBD5E1; border: 1px solid #94A3B8; border-radius: 6px; }"
        )
        self.preview_canvas = QWidget()
        self.preview_canvas.setStyleSheet("background-color: #CBD5E1;")
        self.preview_canvas_layout = QVBoxLayout(self.preview_canvas)
        self.preview_canvas_layout.setContentsMargins(14, 14, 14, 14)
        self.preview_canvas_layout.setSpacing(12)
        self.preview_canvas_layout.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self.preview_scroll.setWidget(self.preview_canvas)
        preview_card.body_layout.addWidget(self.preview_scroll, 1)
        right_splitter.addWidget(preview_card)

        queue_card = SectionCard(
            "Quick Print && Reprint Recent Bills",
            "Select any saved invoice to preview, direct-print, or export PDF",
        )
        search_row = QHBoxLayout()
        search_row.setSpacing(8)
        self.inv_search_edit = QLineEdit()
        self.inv_search_edit.setPlaceholderText("Search invoice no., customer, phone, or vehicle...")
        self.inv_search_edit.textChanged.connect(self.refresh_invoices)
        refresh_inv_btn = QPushButton("Refresh")
        refresh_inv_btn.clicked.connect(self.refresh_invoices)
        search_row.addWidget(self.inv_search_edit, 1)
        search_row.addWidget(refresh_inv_btn)
        queue_card.body_layout.addLayout(search_row)

        self.inv_table = QTableWidget(0, 5)
        self.inv_table.setHorizontalHeaderLabels(
            ["Invoice No.", "Date & Time", "Customer", "Payment", "Grand Total"]
        )
        self.inv_table.verticalHeader().setVisible(False)
        self.inv_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.inv_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.inv_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.inv_table.setAlternatingRowColors(True)
        hdr = self.inv_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.inv_table.itemSelectionChanged.connect(self._on_invoice_selected)
        self.inv_table.doubleClicked.connect(self._on_open_full_preview)
        queue_card.body_layout.addWidget(self.inv_table, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.direct_print_btn = QPushButton("Direct Print Selected")
        self.direct_print_btn.setProperty("variant", "success")
        self.direct_print_btn.clicked.connect(self._on_direct_print_selected)
        self.full_preview_btn = QPushButton("Full Preview / Print...")
        self.full_preview_btn.setProperty("variant", "primary")
        self.full_preview_btn.clicked.connect(self._on_open_full_preview)
        self.save_pdf_btn = QPushButton("Save PDF...")
        self.save_pdf_btn.clicked.connect(self._on_save_selected_pdf)
        self.open_pdf_btn = QPushButton("Open PDF")
        self.open_pdf_btn.clicked.connect(self._on_open_selected_pdf)
        btn_row.addWidget(self.direct_print_btn)
        btn_row.addWidget(self.full_preview_btn)
        btn_row.addWidget(self.save_pdf_btn)
        btn_row.addWidget(self.open_pdf_btn)
        btn_row.addStretch()
        queue_card.body_layout.addLayout(btn_row)

        right_splitter.addWidget(queue_card)
        right_splitter.setStretchFactor(0, 3)
        right_splitter.setStretchFactor(1, 2)

        splitter.addWidget(left_scroll)
        splitter.addWidget(right_splitter)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 3)
        root.addWidget(splitter, 1)

    def _populate_printers(self, probe_hardware: bool = False) -> None:
        if probe_hardware or not self._has_probed_printers:
            self._known_printers = list(QPrinterInfo.availablePrinters())
            self._has_probed_printers = True
        self._default_printer_name = QPrinterInfo.defaultPrinterName()
        self.printer_combo.clear()
        self.printer_combo.addItem("(System Default Printer)", "")
        for info in self._known_printers:
            pname = info.printerName()
            label = f"{pname} (System Default)" if pname == self._default_printer_name else pname
            self.printer_combo.addItem(label, pname)

    def _on_refresh_printers_clicked(self) -> None:
        current = str(self.printer_combo.currentData() or "")
        self._populate_printers(probe_hardware=True)
        if current and self.printer_combo.findData(current) < 0:
            self.printer_combo.addItem(f"{current} (Offline / Other PC)", current)
        idx = self.printer_combo.findData(current)
        if idx >= 0:
            self.printer_combo.setCurrentIndex(idx)
        self._update_printer_status_label()

    def _update_printer_status_label(self) -> None:
        chosen = str(self.printer_combo.currentData() or "").strip()
        default_name = self._default_printer_name
        available = {p.printerName() for p in self._known_printers}
        if not available:
            self.printer_status_lbl.setText(
                "No Windows printers detected. 'Save PDF...' and 'Open PDF' remain available."
            )
            return
        if not chosen:
            txt = (
                f"Using Windows Default Printer: {default_name or 'None'}"
                if default_name
                else "No Windows default printer set — will use first available printer."
            )
        elif chosen in available:
            txt = f"Ready on this PC: {chosen}"
        else:
            txt = (
                f"Saved printer '{chosen}' is not attached to this PC "
                f"(will use '{default_name or 'first available'}' until changed)."
            )
        self.printer_status_lbl.setText(txt)

    def load_settings(self, refresh_hardware: bool = False) -> None:
        s = self.db.get_settings()
        self._loading_ui = True
        try:
            if refresh_hardware or self.printer_combo.count() == 0:
                self._populate_printers(probe_hardware=refresh_hardware)
            saved_printer = (s.get("receipt_default_printer") or "").strip()
            if saved_printer and self.printer_combo.findData(saved_printer) < 0:
                self.printer_combo.addItem(f"{saved_printer} (Offline / Other PC)", saved_printer)
            pr_idx = self.printer_combo.findData(saved_printer)
            self.printer_combo.setCurrentIndex(pr_idx if pr_idx >= 0 else 0)

            paper_idx = self.paper_size_combo.findData(s.get("receipt_paper_size", "A5"))
            self.paper_size_combo.setCurrentIndex(paper_idx if paper_idx >= 0 else 0)
            self.a5_on_a4_cb.setChecked(s.get("receipt_a5_on_a4", "1") != "0")

            mode_idx = self.checkout_mode_combo.findData(
                (s.get("receipt_auto_print_mode") or "ask").strip().lower()
            )
            self.checkout_mode_combo.setCurrentIndex(mode_idx if mode_idx >= 0 else 0)

            try:
                copies = int(s.get("receipt_default_copies", "1") or 1)
            except (TypeError, ValueError):
                copies = 1
            self.copies_spin.setValue(max(1, min(20, copies)))

            show_title = s.get("receipt_show_bill_title", "1") != "0"
            self.show_title_cb.setChecked(show_title)
            self.bill_title_edit.setText(s.get("receipt_bill_title", "TAX INVOICE"))
            self.bill_title_edit.setEnabled(show_title)
            self.show_actual_cb.setChecked(s.get("receipt_show_actual_amount", "1") != "0")
            self._sync_control_states()
            self._update_printer_status_label()
            self._settings_snapshot = self._raw_form_state()
        finally:
            self._loading_ui = False
        self._render_live_preview()

    def _sync_control_states(self) -> None:
        is_a5 = str(self.paper_size_combo.currentData() or "A5") == "A5"
        self.a5_on_a4_cb.setEnabled(is_a5)
        self.bill_title_edit.setEnabled(self.show_title_cb.isChecked())

    def _current_options(self) -> ReceiptOptions:
        return ReceiptOptions(
            paper_size=str(self.paper_size_combo.currentData() or "A5"),
            bill_title=self.bill_title_edit.text().strip() or "TAX INVOICE",
            show_bill_title=self.show_title_cb.isChecked(),
            show_actual_amount=self.show_actual_cb.isChecked(),
            show_terms=True,
            a5_on_a4=self.a5_on_a4_cb.isChecked(),
        )

    def _effective_settings(self) -> dict[str, str]:
        merged = dict(self.db.get_settings())
        merged.update(
            {
                "receipt_default_printer": str(self.printer_combo.currentData() or ""),
                "receipt_paper_size": str(self.paper_size_combo.currentData() or "A5"),
                "receipt_a5_on_a4": "1" if self.a5_on_a4_cb.isChecked() else "0",
                "receipt_auto_print_mode": str(self.checkout_mode_combo.currentData() or "ask"),
                "receipt_default_copies": str(self.copies_spin.value()),
                "receipt_show_bill_title": "1" if self.show_title_cb.isChecked() else "0",
                "receipt_bill_title": self.bill_title_edit.text().strip() or "TAX INVOICE",
                "receipt_show_actual_amount": "1" if self.show_actual_cb.isChecked() else "0",
            }
        )
        return merged

    def _raw_form_state(self) -> dict[str, str]:
        return {
            "receipt_default_printer": str(self.printer_combo.currentData() or ""),
            "receipt_paper_size": str(self.paper_size_combo.currentData() or "A5"),
            "receipt_a5_on_a4": "1" if self.a5_on_a4_cb.isChecked() else "0",
            "receipt_auto_print_mode": str(self.checkout_mode_combo.currentData() or "ask"),
            "receipt_default_copies": str(self.copies_spin.value()),
            "receipt_show_bill_title": "1" if self.show_title_cb.isChecked() else "0",
            "receipt_bill_title": self.bill_title_edit.text(),
            "receipt_show_actual_amount": "1" if self.show_actual_cb.isChecked() else "0",
        }

    def has_unsaved_changes(self) -> bool:
        return bool(self._settings_snapshot) and self._raw_form_state() != self._settings_snapshot

    def save_settings(self) -> None:
        updates = {
            "receipt_default_printer": str(self.printer_combo.currentData() or ""),
            "receipt_paper_size": str(self.paper_size_combo.currentData() or "A5"),
            "receipt_a5_on_a4": "1" if self.a5_on_a4_cb.isChecked() else "0",
            "receipt_auto_print_mode": str(self.checkout_mode_combo.currentData() or "ask"),
            "receipt_default_copies": str(self.copies_spin.value()),
            "receipt_show_bill_title": "1" if self.show_title_cb.isChecked() else "0",
            "receipt_bill_title": self.bill_title_edit.text().strip() or "TAX INVOICE",
            "receipt_show_actual_amount": "1" if self.show_actual_cb.isChecked() else "0",
        }
        self.db.update_settings(updates)
        self._settings_snapshot = self._raw_form_state()
        self._update_printer_status_label()
        self.print_settings_saved.emit()
        QMessageBox.information(self, "Print Setup Saved", "Print preferences for this PC have been saved.")

    def _on_preview_option_changed(self) -> None:
        if self._loading_ui:
            return
        self._sync_control_states()
        self._render_live_preview()

    def _clear_preview(self) -> None:
        while self.preview_canvas_layout.count():
            item = self.preview_canvas_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                if isinstance(w, QLabel):
                    w.clear()
                w.deleteLater()
        self._preview_labels.clear()
        self._preview_images.clear()

    def _render_live_preview(self) -> None:
        eff = self._effective_settings()
        opts = self._current_options()
        inv = self._selected_preview_invoice or create_sample_test_invoice(eff)
        self._clear_preview()
        self._preview_images = render_receipt_preview_images(inv, eff, opts, dpi=140)

        avail_w = max(320, self.preview_scroll.viewport().width() - 36)
        target_w = min(avail_w, 420 if opts.paper_size == "THERMAL_80" else 560)
        for img in self._preview_images:
            lbl = QLabel()
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setStyleSheet("background: #FFFFFF; border: 1px solid #94A3B8;")
            pix = QPixmap.fromImage(img).scaledToWidth(
                target_w, Qt.TransformationMode.SmoothTransformation
            )
            lbl.setPixmap(pix)
            lbl.setFixedSize(pix.size())
            self._preview_labels.append(lbl)
            self.preview_canvas_layout.addWidget(lbl, 0, Qt.AlignmentFlag.AlignHCenter)

        if self._selected_preview_invoice is not None:
            self.preview_source_lbl.setText(
                f"Showing: {inv.invoice_number} ({len(self._preview_images)} page)"
                if len(self._preview_images) == 1
                else f"Showing: {inv.invoice_number} ({len(self._preview_images)} pages)"
            )
            self.reset_sample_btn.setVisible(True)
        else:
            self.preview_source_lbl.setText(
                f"Showing: Sample Test Bill ({len(self._preview_images)} page)"
                if len(self._preview_images) == 1
                else f"Showing: Sample Test Bill ({len(self._preview_images)} pages)"
            )
            self.reset_sample_btn.setVisible(False)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._preview_images and self._preview_labels:
            avail_w = max(320, self.preview_scroll.viewport().width() - 36)
            target_w = min(avail_w, 420 if self._current_options().paper_size == "THERMAL_80" else 560)
            for img, lbl in zip(self._preview_images, self._preview_labels):
                pix = QPixmap.fromImage(img).scaledToWidth(
                    target_w, Qt.TransformationMode.SmoothTransformation
                )
                lbl.setPixmap(pix)
                lbl.setFixedSize(pix.size())

    def closeEvent(self, event) -> None:
        self._clear_preview()
        super().closeEvent(event)

    def apply_theme(self, theme: ThemeSpec | None = None) -> None:
        _ = theme or get_active_theme()
        self._update_printer_status_label()

    def refresh_invoices(self) -> None:
        currency = self.db.get_setting("currency_symbol", "₹")
        self._invoices_cache = self.db.list_invoices(limit=150, search=self.inv_search_edit.text())
        self.inv_table.setUpdatesEnabled(False)
        try:
            self.inv_table.setRowCount(len(self._invoices_cache))
            for r, inv in enumerate(self._invoices_cache):
                vals = [
                    inv.invoice_number,
                    inv.created_at,
                    inv.customer_name,
                    inv.payment_method,
                    f"{currency}{inv.grand_total:,.2f}",
                ]
                for c, val in enumerate(vals):
                    item = QTableWidgetItem(val)
                    if c == 4:
                        item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                    self.inv_table.setItem(r, c, item)
        finally:
            self.inv_table.setUpdatesEnabled(True)

    def _selected_invoice(self) -> Invoice | None:
        row = self.inv_table.currentRow()
        if row < 0 or row >= len(self._invoices_cache):
            return None
        inv_id = self._invoices_cache[row].id
        return self.db.get_invoice_with_items(inv_id) if inv_id is not None else None

    def _on_invoice_selected(self) -> None:
        inv = self._selected_invoice()
        self._selected_preview_invoice = inv
        self._render_live_preview()

    def _show_sample_preview(self) -> None:
        self.inv_table.clearSelection()
        self._selected_preview_invoice = None
        self._render_live_preview()

    def _direct_print_target(self, invoice: Invoice) -> None:
        eff = self._effective_settings()
        opts = self._current_options()
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        QApplication.processEvents()
        try:
            printer_name, pages = direct_print_invoice(
                invoice,
                eff,
                printer_name=str(self.printer_combo.currentData() or ""),
                options=opts,
                copies=self.copies_spin.value(),
            )
            QMessageBox.information(
                self,
                "Print Sent",
                f"Bill {invoice.invoice_number} ({pages} page(s), {self.copies_spin.value()} copy/copies) "
                f"sent to:\n{printer_name}",
            )
        except Exception as exc:
            QMessageBox.warning(
                self,
                "Print Failed",
                f"Could not print bill {invoice.invoice_number}:\n{exc}",
            )
        finally:
            QApplication.restoreOverrideCursor()

    def _on_test_print(self) -> None:
        eff = self._effective_settings()
        sample = create_sample_test_invoice(eff)
        self._direct_print_target(sample)

    def _on_save_test_pdf(self) -> None:
        eff = self._effective_settings()
        opts = self._current_options()
        sample = create_sample_test_invoice(eff)
        EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
        default_name = str(EXPORTS_DIR / f"TEST_BILL_{opts.paper_size}.pdf")
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "Save Test Bill PDF",
            default_name,
            "PDF Files (*.pdf)",
        )
        if not file_path:
            return
        save_receipt_pdf(sample, eff, file_path, options=opts)
        QMessageBox.information(self, "PDF Saved", f"Test bill PDF saved to:\n{file_path}")

    def _require_selected_invoice(self) -> Invoice | None:
        inv = self._selected_invoice()
        if inv is None:
            QMessageBox.information(
                self,
                "Select Invoice",
                "Select an invoice from the Quick Print & Reprint table first.",
            )
        return inv

    def _on_direct_print_selected(self) -> None:
        inv = self._require_selected_invoice()
        if inv is not None:
            self._direct_print_target(inv)

    def _on_open_full_preview(self) -> None:
        inv = self._require_selected_invoice()
        if inv is None:
            return
        show_receipt_preview(
            self,
            inv,
            self._effective_settings(),
            on_preferences_changed=self._save_preferences_from_dialog,
        )

    def _save_preferences_from_dialog(self, updates: dict[str, str]) -> None:
        self.db.update_settings(updates)
        self.load_settings(refresh_hardware=False)
        self.print_settings_saved.emit()

    def _on_save_selected_pdf(self) -> None:
        inv = self._require_selected_invoice()
        if inv is None:
            return
        opts = self._current_options()
        EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
        safe_inv = safe_filename_part(inv.invoice_number)
        default_name = str(EXPORTS_DIR / f"{safe_inv}_{opts.paper_size}.pdf")
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "Save Bill as PDF",
            default_name,
            "PDF Files (*.pdf)",
        )
        if not file_path:
            return
        save_receipt_pdf(inv, self._effective_settings(), file_path, options=opts)
        QMessageBox.information(self, "PDF Saved", f"Bill PDF saved to:\n{file_path}")

    def _on_open_selected_pdf(self) -> None:
        inv = self._require_selected_invoice()
        if inv is None:
            return
        opts = self._current_options()
        eff = self._effective_settings()
        tmp_dir = Path(tempfile.gettempdir()) / "ss_auto_spare_parts_bills"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        safe_inv = safe_filename_part(inv.invoice_number)
        pdf_path = tmp_dir / f"{safe_inv}_{opts.paper_size}.pdf"
        try:
            save_receipt_pdf(inv, eff, pdf_path, options=opts)
        except Exception:
            pdf_path = tmp_dir / f"{safe_inv}_{opts.paper_size}_{uuid.uuid4().hex[:6]}.pdf"
            save_receipt_pdf(inv, eff, pdf_path, options=opts)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(pdf_path)))
