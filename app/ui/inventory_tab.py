"""Redesigned Inventory Catalog page with Multi-Select and Bulk Actions."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.config import DEFAULT_CATEGORIES, EXPORTS_DIR
from app.database import DatabaseManager
from app.import_export import export_parts_csv, export_parts_xlsx, import_parts_from_file
from app.models import Part
from app.ui.part_dialog import PartDialog
from app.ui.theme import ThemeSpec, get_active_theme, make_blue_dot_icon
from app.ui.widgets import SectionCard


class InventoryTab(QWidget):
    """Manage parts catalog, multi-select bulk stock/delete/bill actions, and CSV/Excel import-export."""

    inventory_changed = Signal()
    new_badges_updated = Signal()
    send_parts_to_bill_requested = Signal(list)

    def __init__(self, db: DatabaseManager, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.db = db
        self._parts_cache: list[Part] = []
        self._checked_part_ids: set[int] = set()
        self._blue_dot_icon = make_blue_dot_icon(11, "#2563EB")
        self._updating_checks = False
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        # Toolbar card
        toolbar_card = SectionCard()
        toolbar_layout = QHBoxLayout()
        toolbar_layout.setSpacing(10)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(
            "Search barcode, part number, name, brand, vehicle, or rack..."
        )
        self.search_edit.setMinimumHeight(34)
        self.search_edit.textChanged.connect(self.refresh)

        self.category_filter = QComboBox()
        self.category_filter.addItem("All")
        self.category_filter.addItems(DEFAULT_CATEGORIES)
        self.category_filter.setMinimumWidth(160)
        self.category_filter.currentTextChanged.connect(self.refresh)

        self.low_stock_cb = QCheckBox("Low Stock Only")
        self.low_stock_cb.toggled.connect(self.refresh)

        self.new_only_cb = QCheckBox("New Only")
        self.new_only_cb.toggled.connect(self.refresh)

        self.add_btn = QPushButton("+ Add Part")
        self.add_btn.setProperty("variant", "primary")
        self.add_btn.clicked.connect(lambda: self.add_part())

        self.data_btn = QPushButton("Import / Export")
        data_menu = QMenu(self.data_btn)
        data_menu.addAction("Import CSV or Excel (.xlsx)...", self.import_parts)
        data_menu.addSeparator()
        data_menu.addAction("Export All Visible to Excel (.xlsx)...", lambda: self.export_xlsx(selected_only=False))
        data_menu.addAction("Export All Visible to CSV...", lambda: self.export_csv(selected_only=False))
        data_menu.addSeparator()
        data_menu.addAction("Export Selected to Excel (.xlsx)...", lambda: self.export_xlsx(selected_only=True))
        data_menu.addAction("Export Selected to CSV...", lambda: self.export_csv(selected_only=True))
        self.data_btn.setMenu(data_menu)

        toolbar_layout.addWidget(self.search_edit, 2)
        toolbar_layout.addWidget(self.category_filter)
        toolbar_layout.addWidget(self.low_stock_cb)
        toolbar_layout.addWidget(self.new_only_cb)
        toolbar_layout.addWidget(self.data_btn)
        toolbar_layout.addWidget(self.add_btn)
        toolbar_card.body_layout.addLayout(toolbar_layout)
        layout.addWidget(toolbar_card)

        # Main Catalog Card
        catalog_card = SectionCard(
            "Spare Parts Catalog",
            "Double-click to edit • Check boxes or Ctrl/Shift+Click to select multiple",
        )

        self.select_all_cb = QCheckBox("Select All")
        self.select_all_cb.toggled.connect(self._on_select_all_toggled)

        self.count_badge = QLabel("0 part(s)")
        self.new_badge_btn = QPushButton("0 New")
        self.new_badge_btn.setToolTip(
            "Click to clear blue dots on selected new items (or all new items)"
        )
        self.new_badge_btn.clicked.connect(self._mark_new_items_seen)
        self.new_badge_btn.setVisible(False)
        self._apply_badges_theme(get_active_theme())
        self.edit_btn = QPushButton("Edit")
        self.edit_btn.clicked.connect(self.edit_selected_part)
        self.to_bill_btn = QPushButton("To Bill")
        self.to_bill_btn.setProperty("variant", "primary")
        self.to_bill_btn.setToolTip("Add selected item(s) to the active customer bill")
        self.to_bill_btn.clicked.connect(self._send_selected_to_bill)
        self.stock_in_btn = QPushButton("+ Stock In")
        self.stock_in_btn.setProperty("variant", "success")
        self.stock_in_btn.clicked.connect(lambda: self._adjust_selected_stock(incoming=True))
        self.stock_out_btn = QPushButton("- Stock Out")
        self.stock_out_btn.setProperty("variant", "warning")
        self.stock_out_btn.clicked.connect(lambda: self._adjust_selected_stock(incoming=False))
        self.delete_btn = QPushButton("Delete")
        self.delete_btn.setProperty("variant", "danger")
        self.delete_btn.clicked.connect(self.delete_selected_parts)

        catalog_card.add_header_widget(self.select_all_cb)
        catalog_card.add_header_widget(self.count_badge)
        catalog_card.add_header_widget(self.new_badge_btn)
        catalog_card.add_header_widget(self.edit_btn)
        catalog_card.add_header_widget(self.to_bill_btn)
        catalog_card.add_header_widget(self.stock_in_btn)
        catalog_card.add_header_widget(self.stock_out_btn)
        catalog_card.add_header_widget(self.delete_btn)

        self.table = QTableWidget(0, 13)
        self.table.setHorizontalHeaderLabels(
            [
                "",
                "Barcode",
                "Part No.",
                "Part Name",
                "Category",
                "Brand",
                "Vehicle Fit",
                "Rack / Bin",
                "Buy Cost",
                "MRP",
                "Sell Price",
                "Avail Qty",
                "Min Qty",
            ]
        )
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 36)
        self.table.setColumnWidth(1, 102)
        self.table.setColumnWidth(2, 84)
        self.table.setColumnWidth(4, 100)
        self.table.setColumnWidth(5, 84)
        self.table.setColumnWidth(7, 82)
        self.table.setColumnWidth(8, 76)
        self.table.setColumnWidth(9, 76)
        self.table.setColumnWidth(10, 84)
        self.table.setColumnWidth(11, 82)
        self.table.setColumnWidth(12, 72)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(36)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.doubleClicked.connect(self._on_row_double_clicked)
        self.table.itemChanged.connect(self._on_item_changed)
        self.table.itemSelectionChanged.connect(self._update_selection_badge)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_row_context_menu)
        catalog_card.body_layout.addWidget(self.table, 1)

        layout.addWidget(catalog_card, 1)

    def _reload_categories(self) -> None:
        current = self.category_filter.currentText()
        cats = ["All"] + list(dict.fromkeys(DEFAULT_CATEGORIES + self.db.get_categories()))
        existing = [
            self.category_filter.itemText(i) for i in range(self.category_filter.count())
        ]
        if existing == cats:
            return
        self.category_filter.blockSignals(True)
        self.category_filter.clear()
        self.category_filter.addItems(cats)
        idx = self.category_filter.findText(current)
        self.category_filter.setCurrentIndex(idx if idx >= 0 else 0)
        self.category_filter.blockSignals(False)

    def _apply_badges_theme(self, t: ThemeSpec) -> None:
        self._blue_dot_icon = make_blue_dot_icon(11, t.accent, t.accent_soft_border)
        self.new_badge_btn.setIcon(make_blue_dot_icon(10, t.accent, t.accent_soft_border))
        self.new_badge_btn.setStyleSheet(
            f"background:{t.accent_soft}; color:{t.accent_soft_text}; "
            f"border:1px solid {t.accent_soft_border}; "
            "border-radius:10px; padding:3px 10px; font-size:11.5px; font-weight:700;"
        )

    def apply_theme(self, theme: ThemeSpec) -> None:
        self._apply_badges_theme(theme)
        self.refresh()

    def refresh(self) -> None:
        t = get_active_theme()
        self._apply_badges_theme(t)
        self._reload_categories()
        currency = self.db.get_setting("currency_symbol", "₹")
        existing_ids = self.db.get_all_part_ids()
        self._checked_part_ids.intersection_update(existing_ids)
        self._parts_cache = self.db.list_parts(
            search=self.search_edit.text(),
            category=self.category_filter.currentText(),
            low_stock_only=self.low_stock_cb.isChecked(),
            new_only=self.new_only_cb.isChecked(),
        )

        new_part_tint = QColor(t.accent_soft)
        new_name_color = QColor(t.accent_soft_text)
        bold_font = QFont()
        bold_font.setBold(True)

        self._updating_checks = True
        self.table.blockSignals(True)
        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(len(self._parts_cache))
            for r, part in enumerate(self._parts_cache):
                chk_item = QTableWidgetItem()
                chk_item.setFlags(
                    Qt.ItemFlag.ItemIsUserCheckable
                    | Qt.ItemFlag.ItemIsEnabled
                    | Qt.ItemFlag.ItemIsSelectable
                )
                chk_item.setCheckState(
                    Qt.CheckState.Checked
                    if (part.id in self._checked_part_ids)
                    else Qt.CheckState.Unchecked
                )
                chk_item.setData(Qt.ItemDataRole.UserRole, part.id)
                if part.is_new:
                    chk_item.setBackground(new_part_tint)
                self.table.setItem(r, 0, chk_item)

                row_vals = [
                    part.barcode or "-",
                    part.part_number or "-",
                    part.name,
                    part.category,
                    part.brand or "-",
                    part.vehicle_compatibility or "-",
                    part.rack_location or "-",
                    f"{currency}{part.cost_price:.2f}",
                    f"{currency}{part.mrp:.2f}" if part.mrp > 0 else "-",
                    f"{currency}{part.selling_price:.2f}",
                    str(part.quantity),
                    str(part.min_stock),
                ]
                for offset, val in enumerate(row_vals, start=1):
                    item = QTableWidgetItem(val)
                    item.setData(Qt.ItemDataRole.UserRole, part.id)
                    if offset in (8, 9, 10, 11, 12):
                        item.setTextAlignment(
                            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                        )
                    if part.is_new:
                        item.setBackground(new_part_tint)
                        item.setToolTip(
                            "New item added — edit or click 'Mark Seen' to clear the blue dot"
                        )
                        if offset == 3:
                            item.setIcon(self._blue_dot_icon)
                            item.setForeground(new_name_color)
                            item.setFont(bold_font)
                    if part.is_low_stock and offset == 11:
                        item.setForeground(QColor(t.danger))
                        item.setFont(bold_font)
                    elif offset == 12:
                        item.setForeground(QColor(t.text_muted))
                    self.table.setItem(r, offset, item)
        finally:
            self.table.blockSignals(False)
            self.table.setUpdatesEnabled(True)
            self._updating_checks = False

        self._update_new_badge()
        self._update_selection_badge()

    def _update_new_badge(self) -> None:
        new_count = self.db.count_new_parts()
        if new_count > 0:
            self.new_badge_btn.setText(f"{new_count} New • Mark Seen")
            self.new_badge_btn.setVisible(True)
        else:
            self.new_badge_btn.setVisible(False)

    def _mark_new_items_seen(self) -> None:
        selected_new_ids = [
            p.id for p in self.selected_parts() if p.id is not None and p.is_new
        ]
        if selected_new_ids:
            self.db.mark_parts_seen(selected_new_ids)
        else:
            self.db.mark_parts_seen(None)
        self.refresh()
        self.new_badges_updated.emit()

    def _show_row_context_menu(self, pos) -> None:
        row = self.table.rowAt(pos.y())
        if row < 0 or row >= len(self._parts_cache):
            return
        part = self._parts_cache[row]
        menu = QMenu(self)
        if part.is_new and part.id is not None:
            clear_act = menu.addAction("Mark Blue Dot as Seen")
            clear_act.triggered.connect(
                lambda: (
                    self.db.mark_parts_seen([part.id]),
                    self.refresh(),
                    self.new_badges_updated.emit(),
                )
            )
            menu.addSeparator()
        edit_act = menu.addAction("Edit Part Details")
        edit_act.triggered.connect(lambda: self._open_edit_dialog(part))
        if not menu.isEmpty():
            menu.exec(self.table.viewport().mapToGlobal(pos))

    def _open_edit_dialog(self, part: Part) -> None:
        dlg = PartDialog(self.db, part=part, parent=self)
        if dlg.exec():
            if part.id is not None and part.is_new:
                self.db.mark_parts_seen([part.id])
            self.refresh()
            self.inventory_changed.emit()

    def _checked_parts(self) -> list[Part]:
        checked: list[Part] = []
        for r in range(min(self.table.rowCount(), len(self._parts_cache))):
            chk = self.table.item(r, 0)
            if chk is not None and chk.checkState() == Qt.CheckState.Checked:
                checked.append(self._parts_cache[r])
        return checked

    def _highlighted_parts(self) -> list[Part]:
        rows = sorted({idx.row() for idx in self.table.selectionModel().selectedRows()})
        return [self._parts_cache[r] for r in rows if 0 <= r < len(self._parts_cache)]

    def selected_parts(self) -> list[Part]:
        """Return checked rows if any checkboxes are ticked, otherwise highlighted rows."""
        checked = self._checked_parts()
        return checked if checked else self._highlighted_parts()

    def _on_select_all_toggled(self, checked: bool) -> None:
        if self._updating_checks:
            return
        self._updating_checks = True
        self.table.blockSignals(True)
        try:
            state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
            for r in range(self.table.rowCount()):
                item = self.table.item(r, 0)
                if item is not None:
                    item.setCheckState(state)
                    part_id = item.data(Qt.ItemDataRole.UserRole)
                    if part_id is not None:
                        if checked:
                            self._checked_part_ids.add(int(part_id))
                        else:
                            self._checked_part_ids.discard(int(part_id))
        finally:
            self.table.blockSignals(False)
            self.table.setUpdatesEnabled(True)
            self._updating_checks = False
        self._update_selection_badge()

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if not self._updating_checks and item.column() == 0:
            part_id = item.data(Qt.ItemDataRole.UserRole)
            if part_id is not None:
                if item.checkState() == Qt.CheckState.Checked:
                    self._checked_part_ids.add(int(part_id))
                else:
                    self._checked_part_ids.discard(int(part_id))
            self._update_selection_badge()

    def _update_selection_badge(self) -> None:
        total = len(self._parts_cache)
        checked = self._checked_parts()
        sel = self.selected_parts()

        # Sync Select All checkbox without triggering toggle handler
        self._updating_checks = True
        self.select_all_cb.blockSignals(True)
        self.select_all_cb.setChecked(total > 0 and len(checked) == total)
        self.select_all_cb.blockSignals(False)
        self._updating_checks = False

        t = get_active_theme()
        if len(sel) > 0:
            self.count_badge.setText(f"{total} part(s) • {len(sel)} selected")
            self.count_badge.setStyleSheet(
                f"background:{t.accent_soft}; color:{t.accent_soft_text}; border:1px solid {t.accent_soft_border}; "
                "border-radius:10px; padding:3px 10px; font-size:11.5px; font-weight:700;"
            )
        else:
            self.count_badge.setText(f"{total} part(s)")
            self.count_badge.setStyleSheet(
                f"background:{t.subtle_bg}; color:{t.text_secondary}; border:1px solid {t.border}; "
                "border-radius:10px; padding:3px 10px; font-size:11.5px; font-weight:600;"
            )

    def _on_row_double_clicked(self, index) -> None:
        if index.column() == 0:
            return
        row = index.row()
        if 0 <= row < len(self._parts_cache):
            self._open_edit_dialog(self._parts_cache[row])

    def add_part(self, prefill_barcode: str = "") -> Part | None:
        dlg = PartDialog(self.db, prefill_barcode=prefill_barcode, parent=self)
        if dlg.exec():
            self.refresh()
            self.inventory_changed.emit()
            if dlg.saved_part_id is not None:
                return self.db.get_part_by_id(dlg.saved_part_id)
        return None

    def edit_selected_part(self) -> None:
        parts = self.selected_parts()
        if not parts:
            QMessageBox.information(self, "Select Part", "Please select a part row to edit.")
            return
        if len(parts) > 1:
            QMessageBox.information(
                self,
                "Multiple Parts Selected",
                "Please select only one part to edit its details (or double-click a row).",
            )
            return
        self._open_edit_dialog(parts[0])

    def _send_selected_to_bill(self) -> None:
        parts = self.selected_parts()
        if not parts:
            QMessageBox.information(self, "Select Parts", "Select one or more parts to add to the bill.")
            return
        self.send_parts_to_bill_requested.emit(parts)

    def _adjust_selected_stock(self, incoming: bool) -> None:
        parts = [p for p in self.selected_parts() if p.id is not None]
        if not parts:
            QMessageBox.information(self, "Select Parts", "Please select one or more parts first.")
            return
        action = "Stock In (+)" if incoming else "Stock Out (-)"
        prompt = (
            f"{parts[0].name} (Current Qty: {parts[0].quantity})\nEnter quantity:"
            if len(parts) == 1
            else f"Adjust stock for {len(parts)} selected parts.\nEnter quantity per item:"
        )
        qty, ok = QInputDialog.getInt(self, action, prompt, 1, 1, 100_000)
        if not ok:
            return
        delta = qty if incoming else -qty
        mtype = "IN" if incoming else "OUT"
        try:
            self.db.bulk_adjust_stock(
                [p.id for p in parts if p.id is not None],
                delta,
                movement_type=mtype,
                reference="CATALOG",
                note=f"Manual {action} ({len(parts)} item(s))",
            )
            self.refresh()
            self.inventory_changed.emit()
        except ValueError as exc:
            QMessageBox.warning(self, "Stock Error", str(exc))

    def delete_selected_parts(self) -> None:
        parts = [p for p in self.selected_parts() if p.id is not None]
        if not parts:
            QMessageBox.information(self, "Select Parts", "Please select one or more parts to delete.")
            return
        msg = (
            f"Delete '{parts[0].name}' (Barcode: {parts[0].barcode or 'none'}) from inventory?"
            if len(parts) == 1
            else f"Delete {len(parts)} selected spare parts from inventory?"
        )
        reply = QMessageBox.question(
            self,
            "Confirm Delete",
            msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.db.delete_parts([p.id for p in parts if p.id is not None])
            self.refresh()
            self.inventory_changed.emit()

    def import_parts(self) -> None:
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Import Parts from CSV or Excel",
            str(EXPORTS_DIR.parent),
            "Spreadsheets (*.csv *.xlsx *.xlsm)",
        )
        if not file_path:
            return
        try:
            summary = import_parts_from_file(self.db, file_path)
            self.refresh()
            self.inventory_changed.emit()
            QMessageBox.information(
                self,
                "Import Complete",
                f"Added: {summary['added']}\nUpdated: {summary['updated']}\nSkipped: {summary['skipped']}",
            )
        except Exception as exc:
            QMessageBox.critical(self, "Import Failed", str(exc))

    def export_csv(self, selected_only: bool = False) -> None:
        target_parts = self.selected_parts() if selected_only else self._parts_cache
        if selected_only and not target_parts:
            QMessageBox.information(self, "No Selection", "Select one or more parts to export.")
            return
        EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Inventory to CSV",
            str(EXPORTS_DIR / "ss_auto_parts_inventory.csv"),
            "CSV Files (*.csv)",
        )
        if not file_path:
            return
        try:
            count = export_parts_csv(target_parts, file_path)
            QMessageBox.information(self, "Export Complete", f"Exported {count} part(s) to CSV.")
        except Exception as exc:
            QMessageBox.critical(self, "Export Failed", f"Could not export CSV:\n{exc}")

    def export_xlsx(self, selected_only: bool = False) -> None:
        target_parts = self.selected_parts() if selected_only else self._parts_cache
        if selected_only and not target_parts:
            QMessageBox.information(self, "No Selection", "Select one or more parts to export.")
            return
        EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Inventory to Excel",
            str(EXPORTS_DIR / "ss_auto_parts_inventory.xlsx"),
            "Excel Files (*.xlsx)",
        )
        if not file_path:
            return
        try:
            count = export_parts_xlsx(target_parts, file_path)
            QMessageBox.information(self, "Export Complete", f"Exported {count} part(s) to Excel.")
        except Exception as exc:
            QMessageBox.critical(self, "Export Failed", f"Could not export Excel:\n{exc}")
