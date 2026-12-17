"""Redesigned Point-of-Sale / Billing page and Recent Invoices manager."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.barcode_service import normalize_scanned_barcode
from app.config import EXPORTS_DIR
from app.database import DatabaseManager
from app.import_export import export_invoices_xlsx
from app.models import CartItem, Invoice, Part
from app.receipt_printer import (
    direct_print_invoice,
    safe_filename_part,
    save_receipt_pdf,
    show_receipt_preview,
)
from app.ui.theme import ThemeSpec, get_active_theme
from app.ui.widgets import ConfirmDangerDialog, SectionCard


class BillingTab(QWidget):
    """Scan items to build a customer bill, finalize sale, and manage receipts."""

    inventory_changed = Signal()
    print_preferences_saved = Signal()

    def __init__(self, db: DatabaseManager, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.db = db
        self.cart: list[CartItem] = []
        self._invoices_cache: list[Invoice] = []
        self._currency: str = self.db.get_setting("currency_symbol", "₹")
        self._build_ui()
        self.refresh_invoices()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(12)

        # Left side: Active Bill
        bill_card = SectionCard("Active Customer Bill", "Scan barcodes or search parts to add to bill")
        clear_cart_btn = QPushButton("Clear Cart")
        clear_cart_btn.clicked.connect(self._clear_cart)
        remove_btn = QPushButton("Remove Selected")
        remove_btn.clicked.connect(self._remove_selected_cart_item)
        bill_card.add_header_widget(remove_btn)
        bill_card.add_header_widget(clear_cart_btn)

        scan_row = QHBoxLayout()
        scan_row.setSpacing(10)
        self.scan_edit = QLineEdit()
        self.scan_edit.setProperty("is_barcode_input", True)
        self.scan_edit.setMinimumHeight(38)
        self.scan_edit.setStyleSheet("font-size: 13.5px; padding: 4px 12px;")
        self.scan_edit.setPlaceholderText("Scan barcode or enter part number / name to add to bill...")
        self.scan_edit.returnPressed.connect(self._add_by_search_or_scan)

        add_btn = QPushButton("Add Item")
        add_btn.setProperty("variant", "primary")
        add_btn.setMinimumHeight(38)
        add_btn.clicked.connect(self._add_by_search_or_scan)
        scan_row.addWidget(self.scan_edit, 1)
        scan_row.addWidget(add_btn)
        bill_card.body_layout.addLayout(scan_row)

        self.cart_table = QTableWidget(0, 7)
        self.cart_table.setHorizontalHeaderLabels(
            ["Part Name", "Part No / Barcode", "MRP", "Sell Rate", "Qty", "Disc %", "Selling Total"]
        )
        cart_hdr = self.cart_table.horizontalHeader()
        cart_hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        cart_hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        cart_hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        cart_hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        cart_hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        cart_hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        cart_hdr.setSectionResizeMode(6, QHeaderView.ResizeMode.Fixed)
        self.cart_table.setColumnWidth(1, 90)
        self.cart_table.setColumnWidth(2, 108)
        self.cart_table.setColumnWidth(3, 68)
        self.cart_table.setColumnWidth(4, 56)
        self.cart_table.setColumnWidth(5, 60)
        self.cart_table.setColumnWidth(6, 82)
        self.cart_table.verticalHeader().setVisible(False)
        self.cart_table.verticalHeader().setDefaultSectionSize(40)
        self.cart_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.cart_table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.cart_table.setAlternatingRowColors(True)
        bill_card.body_layout.addWidget(self.cart_table, 1)

        # Lower form row: Customer & Summary cards side by side
        bottom_row = QHBoxLayout()
        bottom_row.setSpacing(12)

        cust_card = SectionCard("Customer && Payment")
        cust_grid = QGridLayout()
        cust_grid.setVerticalSpacing(10)
        cust_grid.setHorizontalSpacing(12)
        cust_grid.setColumnStretch(0, 0)
        cust_grid.setColumnStretch(1, 1)

        self.cust_name_edit = QLineEdit("Walk-in Customer")
        self.cust_phone_edit = QLineEdit()
        self.cust_phone_edit.setPlaceholderText("Optional phone")
        self.vehicle_edit = QLineEdit()
        self.vehicle_edit.setPlaceholderText("e.g. KA-01-AB-1234 / Swift")
        self.payment_combo = QComboBox()
        self.payment_combo.addItems(["Cash", "UPI", "Card", "Bank Transfer", "Credit"])
        self.notes_edit = QLineEdit()
        self.notes_edit.setPlaceholderText("Optional bill notes / remarks")

        for r, (label_text, widget) in enumerate(
            (
                ("Customer:", self.cust_name_edit),
                ("Phone:", self.cust_phone_edit),
                ("Vehicle:", self.vehicle_edit),
                ("Payment:", self.payment_combo),
                ("Notes:", self.notes_edit),
            )
        ):
            lbl = QLabel(label_text)
            lbl.setProperty("textRole", "secondary")
            lbl.setStyleSheet("font-size: 12.5px; font-weight: 600;")
            lbl.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            widget.setMinimumHeight(32)
            widget.setStyleSheet("font-size: 12.5px;")
            cust_grid.addWidget(lbl, r, 0)
            cust_grid.addWidget(widget, r, 1)

        cust_card.body_layout.addLayout(cust_grid)
        cust_card.body_layout.addStretch()

        totals_card = SectionCard("Bill Summary")
        totals_grid = QGridLayout()
        totals_grid.setVerticalSpacing(10)
        totals_grid.setHorizontalSpacing(8)
        totals_grid.setColumnStretch(0, 1)
        totals_grid.setColumnStretch(1, 1)

        lbl_actual = QLabel("MRP (Total)")
        lbl_actual.setProperty("textRole", "heading")
        lbl_actual.setStyleSheet("font-size: 12px; font-weight: 600;")
        self.actual_total_lbl = QLabel("0.00")
        self.actual_total_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.actual_total_lbl.setProperty("textRole", "heading")
        self.actual_total_lbl.setStyleSheet("font-size: 12.5px; font-weight: 700;")

        lbl_auto_disc = QLabel("Auto Disc (vs MRP)")
        lbl_auto_disc.setProperty("textRole", "secondary")
        lbl_auto_disc.setStyleSheet("font-size: 12px; font-weight: 600;")
        self.auto_disc_lbl = QLabel("-")
        self.auto_disc_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        lbl_sub = QLabel("Selling Subtotal")
        lbl_sub.setProperty("textRole", "secondary")
        lbl_sub.setStyleSheet("font-size: 12.5px; font-weight: 600;")
        self.subtotal_lbl = QLabel("0.00")
        self.subtotal_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.subtotal_lbl.setProperty("textRole", "heading")
        self.subtotal_lbl.setStyleSheet("font-size: 13.5px; font-weight: 700;")

        lbl_disc = QLabel("Discount")
        lbl_disc.setProperty("textRole", "secondary")
        lbl_disc.setStyleSheet("font-size: 12.5px; font-weight: 600;")
        self.discount_spin = QDoubleSpinBox()
        self.discount_spin.setRange(0.0, 999_999.0)
        self.discount_spin.setDecimals(2)
        self.discount_spin.setFixedWidth(104)
        self.discount_spin.setMinimumHeight(30)
        self.discount_spin.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.discount_spin.setStyleSheet("font-size: 12.5px;")
        self.discount_spin.valueChanged.connect(self._update_totals)

        self._lbl_you_saved = QLabel("You Saved")
        self.you_saved_lbl = QLabel("0.00")
        self.you_saved_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        lbl_tax = QLabel("Tax / GST")
        lbl_tax.setProperty("textRole", "secondary")
        lbl_tax.setStyleSheet("font-size: 12.5px; font-weight: 600;")
        self.tax_spin = QDoubleSpinBox()
        self.tax_spin.setRange(0.0, 100.0)
        self.tax_spin.setDecimals(2)
        self.tax_spin.setSuffix(" %")
        self.tax_spin.setFixedWidth(104)
        self.tax_spin.setMinimumHeight(30)
        self.tax_spin.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.tax_spin.setStyleSheet("font-size: 12.5px;")
        self.tax_spin.setValue(float(self.db.get_setting("tax_percent", "18.0") or 0.0))
        self.tax_spin.valueChanged.connect(self._update_totals)

        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setProperty("frameRole", "divider")

        lbl_grand = QLabel("Grand Total")
        lbl_grand.setProperty("textRole", "heading")
        lbl_grand.setStyleSheet("font-size: 13.5px; font-weight: 700;")
        lbl_grand.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.grand_total_lbl = QLabel("0.00")
        self.grand_total_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.apply_theme(get_active_theme())

        totals_grid.addWidget(lbl_actual, 0, 0)
        totals_grid.addWidget(self.actual_total_lbl, 0, 1)
        totals_grid.addWidget(lbl_auto_disc, 1, 0)
        totals_grid.addWidget(self.auto_disc_lbl, 1, 1)
        totals_grid.addWidget(lbl_sub, 2, 0)
        totals_grid.addWidget(self.subtotal_lbl, 2, 1)
        totals_grid.addWidget(lbl_disc, 3, 0)
        totals_grid.addWidget(self.discount_spin, 3, 1, Qt.AlignmentFlag.AlignRight)
        totals_grid.addWidget(self._lbl_you_saved, 4, 0)
        totals_grid.addWidget(self.you_saved_lbl, 4, 1)
        totals_grid.addWidget(lbl_tax, 5, 0)
        totals_grid.addWidget(self.tax_spin, 5, 1, Qt.AlignmentFlag.AlignRight)
        totals_grid.addWidget(divider, 6, 0, 1, 2)
        totals_grid.addWidget(lbl_grand, 7, 0)
        totals_grid.addWidget(self.grand_total_lbl, 7, 1)
        totals_card.body_layout.addLayout(totals_grid)
        totals_card.body_layout.addStretch()

        self.checkout_btn = QPushButton("Complete Sale && Print Receipt")
        self.checkout_btn.setProperty("variant", "success")
        self.checkout_btn.setMinimumHeight(40)
        self.checkout_btn.setStyleSheet("font-size: 13px; font-weight: 700;")
        self.checkout_btn.clicked.connect(self._checkout)
        totals_card.body_layout.addWidget(self.checkout_btn)

        bottom_row.addWidget(cust_card, 1)
        bottom_row.addWidget(totals_card, 1)
        bill_card.body_layout.addLayout(bottom_row)

        # Right side: Recent Invoices
        hist_card = SectionCard("Recent Invoices", "Double-click an invoice to print or preview")
        export_inv_btn = QPushButton("Export Excel")
        export_inv_btn.clicked.connect(self._export_invoices)
        self.clear_invoices_btn = QPushButton("Clear Invoices")
        self.clear_invoices_btn.setProperty("variant", "danger")
        self.clear_invoices_btn.setToolTip("Clear all saved recent invoices (requires confirmation)")
        self.clear_invoices_btn.clicked.connect(self._clear_recent_invoices)
        hist_card.add_header_widget(export_inv_btn)
        hist_card.add_header_widget(self.clear_invoices_btn)

        self.inv_search_edit = QLineEdit()
        self.inv_search_edit.setPlaceholderText("Search invoice no, customer, vehicle...")
        self.inv_search_edit.textChanged.connect(self.refresh_invoices)
        hist_card.body_layout.addWidget(self.inv_search_edit)

        self.inv_table = QTableWidget(0, 5)
        self.inv_table.setHorizontalHeaderLabels(
            ["Invoice No", "Date", "Customer", "Pay", "Total"]
        )
        inv_hdr = self.inv_table.horizontalHeader()
        inv_hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        inv_hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        inv_hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        inv_hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        inv_hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.inv_table.setColumnWidth(0, 106)
        self.inv_table.setColumnWidth(1, 112)
        self.inv_table.setColumnWidth(3, 50)
        self.inv_table.setColumnWidth(4, 74)
        self.inv_table.verticalHeader().setVisible(False)
        self.inv_table.verticalHeader().setDefaultSectionSize(34)
        self.inv_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.inv_table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.inv_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.inv_table.setAlternatingRowColors(True)
        self.inv_table.doubleClicked.connect(self._preview_selected_invoice)
        hist_card.body_layout.addWidget(self.inv_table, 1)

        hist_btns = QHBoxLayout()
        preview_btn = QPushButton("Preview / Print Bill")
        preview_btn.setProperty("variant", "primary")
        preview_btn.clicked.connect(self._preview_selected_invoice)
        pdf_btn = QPushButton("Save PDF")
        pdf_btn.clicked.connect(self._save_selected_invoice_pdf)
        hist_btns.addWidget(preview_btn)
        hist_btns.addWidget(pdf_btn)
        hist_btns.addStretch()
        hist_card.body_layout.addLayout(hist_btns)

        splitter.addWidget(bill_card)
        splitter.addWidget(hist_card)
        splitter.setStretchFactor(0, 7)
        splitter.setStretchFactor(1, 4)
        splitter.setSizes([680, 390])
        layout.addWidget(splitter, 1)

    def _add_by_search_or_scan(self) -> None:
        query = normalize_scanned_barcode(self.scan_edit.text())
        self.scan_edit.clear()
        if not query:
            return
        self.add_barcode_to_cart(query, fallback_search=True)

    def add_barcode_to_cart(self, code: str, fallback_search: bool = False) -> bool:
        cleaned = normalize_scanned_barcode(code)
        if not cleaned:
            return False
        part = self.db.get_part_by_barcode(cleaned)
        if part is None and fallback_search:
            matches = self.db.list_parts(search=cleaned)
            if len(matches) == 1:
                part = matches[0]
            elif len(matches) > 1:
                QMessageBox.information(
                    self,
                    "Multiple Matches",
                    f"Found {len(matches)} matching parts for '{cleaned}'. Please enter exact barcode or part number.",
                )
                return False

        if part is None or part.id is None:
            QMessageBox.warning(self, "Not Found", f"No spare part found for '{cleaned}'.")
            return False
        return self._add_part_to_cart(part)

    def refresh_currency(self, currency: str | None = None) -> None:
        self._currency = currency or self.db.get_setting("currency_symbol", "₹")
        self._update_totals()

    def apply_theme(self, theme: ThemeSpec) -> None:
        self.auto_disc_lbl.setStyleSheet(f"font-size: 12px; font-weight: 600; color: {theme.success_text};")
        self._lbl_you_saved.setStyleSheet(f"font-size: 12px; font-weight: 700; color: {theme.success_text};")
        self.you_saved_lbl.setStyleSheet(f"font-size: 12.5px; font-weight: 700; color: {theme.success_text};")
        self.grand_total_lbl.setStyleSheet(f"font-size: 18px; font-weight: 800; color: {theme.success};")

    def add_part_by_id(self, part_id: int) -> bool:
        part = self.db.get_part_by_id(part_id)
        if part is None or part.id is None:
            QMessageBox.warning(self, "Not Found", "Spare part not found in inventory.")
            return False
        return self._add_part_to_cart(part)

    def sync_cart_with_db(self) -> None:
        if not self.cart:
            return
        updated_cart: list[CartItem] = []
        for item in self.cart:
            latest = self.db.get_part_by_id(item.part_id)
            if latest is None or latest.quantity <= 0:
                continue
            item.barcode = latest.barcode
            item.part_number = latest.part_number
            item.name = latest.name
            item.unit_price = latest.selling_price
            item.cost_price = latest.cost_price
            item.mrp = latest.mrp
            item.max_available = latest.quantity
            if item.quantity > latest.quantity:
                item.quantity = latest.quantity
            updated_cart.append(item)
        self.cart = updated_cart
        self._refresh_cart_table()

    def _add_part_to_cart(self, part: Part) -> bool:
        if part.quantity <= 0:
            QMessageBox.warning(self, "Out of Stock", f"'{part.name}' is currently out of stock (Qty: 0).")
            return False

        for item in self.cart:
            if item.part_id == part.id:
                if item.quantity + 1 > part.quantity:
                    QMessageBox.warning(
                        self,
                        "Stock Limit",
                        f"Only {part.quantity} unit(s) of '{part.name}' available.",
                    )
                    return False
                item.quantity += 1
                item.barcode = part.barcode
                item.part_number = part.part_number
                item.name = part.name
                item.unit_price = part.selling_price
                item.max_available = part.quantity
                item.cost_price = part.cost_price
                item.mrp = part.mrp
                self._refresh_cart_table()
                return True

        self.cart.append(
            CartItem(
                part_id=part.id,
                barcode=part.barcode,
                part_number=part.part_number,
                name=part.name,
                unit_price=part.selling_price,
                quantity=1,
                max_available=part.quantity,
                cost_price=part.cost_price,
                mrp=part.mrp,
            )
        )
        self._refresh_cart_table()
        return True

    def add_multiple_parts_to_cart(self, parts: list[Part]) -> None:
        """Add multiple parts selected from Inventory to the active bill."""
        skipped: list[str] = []
        added_count = 0
        for part in parts:
            if part.id is None or part.quantity <= 0:
                skipped.append(part.name)
                continue
            existing = next((c for c in self.cart if c.part_id == part.id), None)
            if existing is not None:
                if existing.quantity + 1 > part.quantity:
                    skipped.append(part.name)
                    continue
                existing.quantity += 1
                existing.barcode = part.barcode
                existing.part_number = part.part_number
                existing.name = part.name
                existing.unit_price = part.selling_price
                existing.max_available = part.quantity
                existing.cost_price = part.cost_price
                existing.mrp = part.mrp
            else:
                self.cart.append(
                    CartItem(
                        part_id=part.id,
                        barcode=part.barcode,
                        part_number=part.part_number,
                        name=part.name,
                        unit_price=part.selling_price,
                        quantity=1,
                        max_available=part.quantity,
                        cost_price=part.cost_price,
                        mrp=part.mrp,
                    )
                )
            added_count += 1
        self._refresh_cart_table()
        if skipped:
            QMessageBox.warning(
                self,
                "Some Items Skipped",
                f"Added {added_count} item(s). Skipped out-of-stock/maxed items:\n- "
                + "\n- ".join(skipped),
            )

    @staticmethod
    def _format_cart_actual(item: CartItem, currency: str) -> str:
        base = f"{currency}{item.actual_total:.2f}"
        if item.actual_total > item.line_total and item.actual_total > 0:
            return f"{base} ({item.effective_discount_percent:.1f}%)"
        return base

    def _refresh_cart_table(self) -> None:
        currency = self.db.get_setting("currency_symbol", "₹")
        self._currency = currency
        self.cart_table.setUpdatesEnabled(False)
        try:
            self.cart_table.setRowCount(len(self.cart))
            for r, item in enumerate(self.cart):
                self.cart_table.setItem(r, 0, QTableWidgetItem(item.name))
                self.cart_table.setItem(r, 1, QTableWidgetItem(item.barcode or item.part_number or "-"))

                actual_item = QTableWidgetItem(self._format_cart_actual(item, currency))
                actual_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.cart_table.setItem(r, 2, actual_item)

                rate_item = QTableWidgetItem(f"{currency}{item.unit_price:.2f}")
                rate_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.cart_table.setItem(r, 3, rate_item)

                if item.max_available > 0 and item.quantity > item.max_available:
                    item.quantity = item.max_available
                qty_spin = QSpinBox()
                qty_spin.setRange(1, max(1, item.max_available))
                qty_spin.setValue(min(item.quantity, max(1, item.max_available)))
                qty_spin.setAlignment(Qt.AlignmentFlag.AlignRight)
                qty_spin.setMinimumHeight(28)
                qty_spin.valueChanged.connect(lambda val, row=r: self._on_qty_changed(row, val))
                self.cart_table.setCellWidget(r, 4, qty_spin)

                disc_spin = QDoubleSpinBox()
                disc_spin.setRange(0.0, 100.0)
                disc_spin.setDecimals(1)
                disc_spin.setValue(item.discount_percent)
                disc_spin.setAlignment(Qt.AlignmentFlag.AlignRight)
                disc_spin.setMinimumHeight(28)
                disc_spin.valueChanged.connect(lambda val, row=r: self._on_disc_changed(row, val))
                self.cart_table.setCellWidget(r, 5, disc_spin)

                total_item = QTableWidgetItem(f"{currency}{item.line_total:.2f}")
                total_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.cart_table.setItem(r, 6, total_item)
        finally:
            self.cart_table.setUpdatesEnabled(True)

        self._update_totals()

    def _on_qty_changed(self, row: int, val: int) -> None:
        if 0 <= row < len(self.cart):
            self.cart[row].quantity = val
            currency = self._currency
            actual_item = self.cart_table.item(row, 2)
            if actual_item:
                actual_item.setText(self._format_cart_actual(self.cart[row], currency))
            total_item = self.cart_table.item(row, 6)
            if total_item:
                total_item.setText(f"{currency}{self.cart[row].line_total:.2f}")
            self._update_totals()

    def _on_disc_changed(self, row: int, val: float) -> None:
        if 0 <= row < len(self.cart):
            self.cart[row].discount_percent = val
            currency = self._currency
            actual_item = self.cart_table.item(row, 2)
            if actual_item:
                actual_item.setText(self._format_cart_actual(self.cart[row], currency))
            total_item = self.cart_table.item(row, 6)
            if total_item:
                total_item.setText(f"{currency}{self.cart[row].line_total:.2f}")
            self._update_totals()

    def _update_totals(self) -> None:
        currency = self._currency
        actual_tot = round(sum(i.actual_total for i in self.cart), 2)
        subtotal = round(sum(i.line_total for i in self.cart), 2)
        if actual_tot > subtotal and actual_tot > 0:
            diff = round(actual_tot - subtotal, 2)
            pct = round((diff / actual_tot) * 100.0, 1)
            self.auto_disc_lbl.setText(f"-{currency}{diff:,.2f} ({pct:.1f}%)")
        else:
            diff = 0.0
            self.auto_disc_lbl.setText("-")
        discount = min(self.discount_spin.value(), subtotal)
        total_saved = round(diff + discount, 2)
        taxable = max(0.0, subtotal - discount)
        tax_amt = round(taxable * (self.tax_spin.value() / 100.0), 2)
        grand = round(taxable + tax_amt, 2)
        self.actual_total_lbl.setText(f"{currency}{actual_tot:,.2f}")
        self.subtotal_lbl.setText(f"{currency}{subtotal:,.2f}")
        self.you_saved_lbl.setText(f"{currency}{total_saved:,.2f}")
        self.grand_total_lbl.setText(f"{currency}{grand:,.2f}")

    def _remove_selected_cart_item(self) -> None:
        rows = sorted(
            {idx.row() for idx in self.cart_table.selectionModel().selectedRows()},
            reverse=True,
        )
        if not rows:
            row = self.cart_table.currentRow()
            if 0 <= row < len(self.cart):
                rows = [row]
        for row in rows:
            if 0 <= row < len(self.cart):
                self.cart.pop(row)
        if rows:
            self._refresh_cart_table()

    def _clear_cart(self) -> None:
        self.cart.clear()
        self.discount_spin.setValue(0.0)
        self._refresh_cart_table()

    def _checkout(self) -> None:
        if not self.cart:
            QMessageBox.information(self, "Empty Cart", "Scan or add at least one item before checkout.")
            return
        subtotal = round(sum(item.line_total for item in self.cart), 2)
        if self.discount_spin.value() > subtotal:
            QMessageBox.warning(
                self,
                "Invalid Discount",
                f"Bill discount ({self.discount_spin.value():.2f}) cannot exceed subtotal ({subtotal:.2f}).",
            )
            self.discount_spin.setFocus()
            return
        try:
            invoice = self.db.create_invoice(
                cart_items=self.cart,
                customer_name=self.cust_name_edit.text(),
                customer_phone=self.cust_phone_edit.text(),
                vehicle_info=self.vehicle_edit.text(),
                overall_discount_amount=self.discount_spin.value(),
                tax_percent=self.tax_spin.value(),
                payment_method=self.payment_combo.currentText(),
                notes=self.notes_edit.text(),
            )
        except Exception as exc:
            QMessageBox.warning(self, "Checkout Failed", str(exc))
            return

        self._clear_cart()
        self.cust_name_edit.setText("Walk-in Customer")
        self.cust_phone_edit.clear()
        self.vehicle_edit.clear()
        self.notes_edit.clear()
        self.refresh_invoices()
        self.inventory_changed.emit()

        settings = self.db.get_settings()
        currency = settings.get("currency_symbol", "₹")
        auto_mode = (settings.get("receipt_auto_print_mode") or "ask").strip().lower()
        try:
            default_copies = max(1, min(20, int(settings.get("receipt_default_copies", "1") or 1)))
        except (TypeError, ValueError):
            default_copies = 1

        if auto_mode == "direct":
            try:
                printer_name, pages = direct_print_invoice(
                    invoice,
                    settings,
                    copies=default_copies,
                )
                QMessageBox.information(
                    self,
                    "Sale Completed & Printed",
                    f"Invoice {invoice.invoice_number} created!\n"
                    f"Grand Total: {currency}{invoice.grand_total:,.2f}\n\n"
                    f"Sent {pages} page(s) ({default_copies} copy/copies) to:\n{printer_name}",
                )
                return
            except Exception as exc:
                open_prev = QMessageBox.warning(
                    self,
                    "Sale Completed — Direct Print Failed",
                    f"Invoice {invoice.invoice_number} was saved ({currency}{invoice.grand_total:,.2f}), "
                    f"but direct print failed:\n{exc}\n\nOpen Print Preview instead?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes,
                )
                if open_prev == QMessageBox.StandardButton.Yes:
                    show_receipt_preview(
                        self,
                        invoice,
                        settings,
                        on_preferences_changed=self._save_print_preferences,
                    )
                return

        if auto_mode == "preview":
            show_receipt_preview(
                self,
                invoice,
                settings,
                on_preferences_changed=self._save_print_preferences,
            )
            return

        if auto_mode == "none":
            QMessageBox.information(
                self,
                "Sale Completed",
                f"Invoice {invoice.invoice_number} created!\nGrand Total: {currency}{invoice.grand_total:,.2f}",
            )
            return

        reply = QMessageBox.question(
            self,
            "Sale Completed",
            f"Invoice {invoice.invoice_number} created!\nGrand Total: {currency}{invoice.grand_total:,.2f}\n\nOpen print preview now?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply == QMessageBox.StandardButton.Yes:
            show_receipt_preview(
                self,
                invoice,
                settings,
                on_preferences_changed=self._save_print_preferences,
            )

    def refresh_invoices(self) -> None:
        currency = self.db.get_setting("currency_symbol", "₹")
        self._currency = currency
        self._invoices_cache = self.db.list_invoices(limit=150, search=self.inv_search_edit.text())
        self.clear_invoices_btn.setEnabled(len(self._invoices_cache) > 0)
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

    def _clear_recent_invoices(self) -> None:
        dlg = ConfirmDangerDialog(
            title="Clear Recent Invoices",
            headline="Warning: Clear all saved invoices?",
            details=(
                "This will permanently delete all invoice records from the Recent Invoices list "
                "(a safety backup of your database will be created automatically first). "
                "Inventory stock counts will not be altered."
            ),
            checkbox_text="I understand this will delete all recent invoices",
            confirm_label="Clear All Invoices",
            parent=self,
        )
        if dlg.exec() != ConfirmDangerDialog.DialogCode.Accepted:
            return
        deleted = self.db.clear_recent_invoices()
        self.refresh_invoices()
        self.inventory_changed.emit()
        QMessageBox.information(
            self,
            "Invoices Cleared",
            f"Cleared {deleted} invoice(s). A database safety backup was created first.",
        )

    def _selected_invoice(self) -> Invoice | None:
        row = self.inv_table.currentRow()
        if row < 0 or row >= len(self._invoices_cache):
            return None
        inv_id = self._invoices_cache[row].id
        return self.db.get_invoice_with_items(inv_id) if inv_id is not None else None

    def _save_print_preferences(self, updates: dict[str, str]) -> None:
        self.db.update_settings(updates)
        self.print_preferences_saved.emit()

    def _preview_selected_invoice(self) -> None:
        inv = self._selected_invoice()
        if inv is None:
            QMessageBox.information(self, "Select Invoice", "Please select an invoice from the history list.")
            return
        show_receipt_preview(
            self,
            inv,
            self.db.get_settings(),
            on_preferences_changed=self._save_print_preferences,
        )

    def _save_selected_invoice_pdf(self) -> None:
        inv = self._selected_invoice()
        if inv is None:
            QMessageBox.information(self, "Select Invoice", "Please select an invoice from the history list.")
            return
        EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "Save Receipt as PDF",
            str(EXPORTS_DIR / f"{safe_filename_part(inv.invoice_number)}.pdf"),
            "PDF Files (*.pdf)",
        )
        if not file_path:
            return
        try:
            save_receipt_pdf(inv, self.db.get_settings(), file_path)
            QMessageBox.information(self, "Saved", f"Receipt saved to:\n{file_path}")
        except Exception as exc:
            QMessageBox.critical(self, "Export Failed", f"Could not save receipt PDF:\n{exc}")

    def _export_invoices(self) -> None:
        EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Invoices to Excel",
            str(EXPORTS_DIR / "ss_auto_parts_invoices.xlsx"),
            "Excel Files (*.xlsx)",
        )
        if not file_path:
            return
        try:
            count = export_invoices_xlsx(self._invoices_cache, file_path)
            QMessageBox.information(self, "Export Complete", f"Exported {count} invoice(s) to Excel.")
        except Exception as exc:
            QMessageBox.critical(self, "Export Failed", f"Could not export invoices:\n{exc}")
