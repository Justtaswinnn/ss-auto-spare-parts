"""Modal dialog for adding or editing a spare part, with live barcode preview & scan support."""

from __future__ import annotations

import sqlite3

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.barcode_service import normalize_scanned_barcode, render_code128_qimage
from app.config import DEFAULT_CATEGORIES
from app.database import DatabaseManager
from app.models import Part
from app.ui.theme import get_active_theme


class PartDialog(QDialog):
    """Add or edit an inventory part."""

    def __init__(
        self,
        db: DatabaseManager,
        part: Part | None = None,
        prefill_barcode: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.part = part
        self.saved_part_id: int | None = part.id if part else None
        self._loaded_qty: int = part.quantity if part is not None else 0
        self._currency: str = self.db.get_setting("currency_symbol", "₹")

        self.setWindowTitle("Edit Spare Part" if part else "Add New Spare Part")
        self.setMinimumWidth(620)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)
        form = QFormLayout()
        form.setVerticalSpacing(10)
        form.setHorizontalSpacing(14)

        # Barcode row with Auto-Generate button
        barcode_row = QHBoxLayout()
        self.barcode_edit = QLineEdit()
        self.barcode_edit.setProperty("is_barcode_input", True)
        self.barcode_edit.setPlaceholderText("Scan barcode or leave blank / click Generate")
        self.barcode_edit.textChanged.connect(self._update_barcode_preview)
        self.barcode_edit.installEventFilter(self)
        self.generate_btn = QPushButton("Generate")
        self.generate_btn.setToolTip("Generate a unique internal store barcode")
        self.generate_btn.clicked.connect(self._generate_barcode)
        barcode_row.addWidget(self.barcode_edit, 1)
        barcode_row.addWidget(self.generate_btn)
        form.addRow("Barcode:", barcode_row)

        self.barcode_preview = QLabel()
        self.barcode_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.barcode_preview.setMinimumHeight(74)
        self.barcode_preview.setStyleSheet(
            "background:#ffffff; border:1px solid #cbd5e1; border-radius:6px; padding:4px;"
        )
        form.addRow("Barcode Preview:", self.barcode_preview)

        self.part_number_edit = QLineEdit()
        self.part_number_edit.setPlaceholderText("e.g. 0986AB1234 / OEM Part No.")
        form.addRow("Part Number:", self.part_number_edit)

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("e.g. Front Brake Pad Set")
        form.addRow("Part Name *:", self.name_edit)

        self.category_combo = QComboBox()
        self.category_combo.setEditable(True)
        categories = list(dict.fromkeys(DEFAULT_CATEGORIES + self.db.get_categories()))
        self.category_combo.addItems(categories)
        form.addRow("Category:", self.category_combo)

        self.brand_edit = QLineEdit()
        self.brand_edit.setPlaceholderText("e.g. Bosch, Brembo, Denso, OEM")
        form.addRow("Brand / Make:", self.brand_edit)

        self.vehicle_edit = QLineEdit()
        self.vehicle_edit.setPlaceholderText("e.g. Swift / Baleno / i20 2018-2024")
        form.addRow("Vehicle Compatibility:", self.vehicle_edit)

        self.rack_edit = QLineEdit()
        self.rack_edit.setPlaceholderText("e.g. Rack A-2, Bin 4")
        form.addRow("Rack / Shelf Location:", self.rack_edit)

        price_row = QHBoxLayout()
        self.cost_spin = QDoubleSpinBox()
        self.cost_spin.setRange(0.0, 9_999_999.0)
        self.cost_spin.setDecimals(2)
        self.cost_spin.setPrefix("Buy Cost: ")
        self.cost_spin.setToolTip(
            "Purchase price you pay supplier (used for Profit & Stock Value; hidden from bills)"
        )
        self.mrp_spin = QDoubleSpinBox()
        self.mrp_spin.setRange(0.0, 9_999_999.0)
        self.mrp_spin.setDecimals(2)
        self.mrp_spin.setPrefix("MRP: ")
        self.mrp_spin.setToolTip(
            "Printed MRP on the box (shown on customer bills; Selling price cannot exceed MRP)"
        )
        self.sell_spin = QDoubleSpinBox()
        self.sell_spin.setRange(0.0, 9_999_999.0)
        self.sell_spin.setDecimals(2)
        self.sell_spin.setPrefix("Sell: ")
        self.sell_spin.setToolTip(
            "Customer selling rate (above Buy Cost for profit, up to MRP)"
        )
        for spin in (self.cost_spin, self.mrp_spin, self.sell_spin):
            spin.valueChanged.connect(self._update_pricing_hint)
        price_row.addWidget(self.cost_spin)
        price_row.addWidget(self.mrp_spin)
        price_row.addWidget(self.sell_spin)
        form.addRow("Pricing:", price_row)

        self.pricing_hint_lbl = QLabel("")
        self.pricing_hint_lbl.setProperty("textRole", "muted")
        self.pricing_hint_lbl.setStyleSheet("font-size: 11.5px;")
        form.addRow("", self.pricing_hint_lbl)

        stock_row = QHBoxLayout()
        self.qty_spin = QSpinBox()
        self.qty_spin.setRange(0, 1_000_000)
        self.qty_spin.setPrefix("Qty: ")
        self.min_stock_spin = QSpinBox()
        self.min_stock_spin.setRange(0, 100_000)
        self.min_stock_spin.setValue(2)
        self.min_stock_spin.setPrefix("Min Alert: ")
        stock_row.addWidget(self.qty_spin)
        stock_row.addWidget(self.min_stock_spin)
        form.addRow("Stock:", stock_row)

        self.notes_edit = QTextEdit()
        self.notes_edit.setMaximumHeight(70)
        self.notes_edit.setPlaceholderText("Supplier info, remarks, alternate part numbers...")
        form.addRow("Notes:", self.notes_edit)

        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        for btn_role in (QDialogButtonBox.StandardButton.Save, QDialogButtonBox.StandardButton.Cancel):
            btn = buttons.button(btn_role)
            if btn is not None:
                btn.setAutoDefault(False)
                btn.setDefault(False)
        buttons.accepted.connect(self._on_save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        if part is not None:
            self._populate(part)
        elif prefill_barcode:
            self.barcode_edit.setText(normalize_scanned_barcode(prefill_barcode))
            self.name_edit.setFocus()
            self._update_pricing_hint()
        else:
            self._update_barcode_preview("")
            self._update_pricing_hint()

    def _populate(self, part: Part) -> None:
        self.barcode_edit.setText(part.barcode)
        self.part_number_edit.setText(part.part_number)
        self.name_edit.setText(part.name)
        self.category_combo.setCurrentText(part.category or "General")
        self.brand_edit.setText(part.brand)
        self.vehicle_edit.setText(part.vehicle_compatibility)
        self.rack_edit.setText(part.rack_location)
        self.cost_spin.setValue(part.cost_price)
        self.mrp_spin.setValue(part.mrp)
        self.sell_spin.setValue(part.selling_price)
        self.qty_spin.setValue(part.quantity)
        self.min_stock_spin.setValue(part.min_stock)
        self.notes_edit.setPlainText(part.notes)
        self._update_barcode_preview(part.barcode)
        self._update_pricing_hint()

    def _update_pricing_hint(self) -> None:
        t = get_active_theme()
        currency = self._currency
        cost = self.cost_spin.value()
        mrp = self.mrp_spin.value()
        sell = self.sell_spin.value()
        if mrp > 0.0 and sell > mrp:
            self.pricing_hint_lbl.setText(
                f"Sell price ({currency}{sell:,.2f}) cannot exceed MRP ({currency}{mrp:,.2f})."
            )
            self.pricing_hint_lbl.setStyleSheet(f"font-size: 11.5px; font-weight: 600; color: {t.danger};")
            return
        profit = sell - cost
        parts_txt = [f"Profit/unit: {currency}{profit:,.2f}"]
        if mrp > 0.0 and sell < mrp:
            disc_pct = ((mrp - sell) / mrp) * 100.0
            parts_txt.append(f"Customer Discount off MRP: {disc_pct:.1f}%")
        if profit < 0.0:
            parts_txt.append("Sell is below Buy Cost (negative profit!)")
            self.pricing_hint_lbl.setStyleSheet(f"font-size: 11.5px; font-weight: 600; color: {t.danger};")
        else:
            self.pricing_hint_lbl.setStyleSheet(f"font-size: 11.5px; font-weight: 600; color: {t.success_text};")
        self.pricing_hint_lbl.setText("   •   ".join(parts_txt))

    def _generate_barcode(self) -> None:
        self.barcode_edit.setText(self.db.generate_unique_barcode())

    def _update_barcode_preview(self, text: str) -> None:
        cleaned = normalize_scanned_barcode(text)
        if not cleaned:
            self.barcode_preview.setPixmap(QPixmap())
            self.barcode_preview.setText("No barcode entered")
            return
        qimg = render_code128_qimage(cleaned, width=320, height=64)
        if qimg is not None:
            self.barcode_preview.setText("")
            self.barcode_preview.setPixmap(QPixmap.fromImage(qimg))
        else:
            self.barcode_preview.setPixmap(QPixmap())
            self.barcode_preview.setText(cleaned)

    def eventFilter(self, watched, event) -> bool:
        if watched is self.barcode_edit and event.type() == QEvent.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if not self.name_edit.text().strip():
                    self.name_edit.setFocus()
                else:
                    self.part_number_edit.setFocus()
                return True
        return super().eventFilter(watched, event)

    def set_scanned_barcode(self, code: str) -> None:
        """Accept a barcode scanned from Serial/Camera while dialog is open."""
        self.barcode_edit.setText(normalize_scanned_barcode(code))

    def _on_save(self) -> None:
        name = self.name_edit.text().strip()
        if not name:
            QMessageBox.warning(self, "Validation Error", "Part Name is required.")
            self.name_edit.setFocus()
            return

        cost = self.cost_spin.value()
        mrp = self.mrp_spin.value()
        sell = self.sell_spin.value()
        if mrp > 0.0 and sell > mrp:
            QMessageBox.warning(
                self,
                "Invalid Selling Price",
                f"Selling price ({sell:.2f}) cannot exceed MRP ({mrp:.2f}).",
            )
            self.sell_spin.setFocus()
            return

        quantity = self.qty_spin.value()
        if self.part is not None and self.part.id is not None:
            latest = self.db.get_part_by_id(self.part.id)
            if latest is None:
                QMessageBox.warning(
                    self,
                    "Part Deleted",
                    "This spare part no longer exists in inventory.",
                )
                return
            if quantity == self._loaded_qty and latest.quantity != self._loaded_qty:
                quantity = latest.quantity

        part = Part(
            id=self.part.id if self.part else None,
            barcode=normalize_scanned_barcode(self.barcode_edit.text()),
            part_number=self.part_number_edit.text().strip(),
            name=name,
            category=self.category_combo.currentText().strip() or "General",
            brand=self.brand_edit.text().strip(),
            vehicle_compatibility=self.vehicle_edit.text().strip(),
            rack_location=self.rack_edit.text().strip(),
            cost_price=cost,
            mrp=mrp,
            selling_price=sell,
            quantity=quantity,
            min_stock=self.min_stock_spin.value(),
            notes=self.notes_edit.toPlainText().strip(),
        )
        try:
            if self.part is None:
                self.saved_part_id = self.db.add_part(part)
            else:
                self.db.update_part(part)
                self.saved_part_id = self.part.id
            self.accept()
        except sqlite3.IntegrityError:
            QMessageBox.warning(
                self,
                "Duplicate Barcode",
                f"Another item already uses barcode '{part.barcode}'.",
            )
        except Exception as exc:
            QMessageBox.critical(self, "Error", f"Failed to save part: {exc}")
