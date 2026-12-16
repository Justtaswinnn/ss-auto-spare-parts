"""Redesigned Barcode Scan Hub for USB Wedge, Serial COM, and Webcam scanning."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QImage, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.barcode_service import list_available_cameras, list_serial_ports, normalize_scanned_barcode
from app.database import DatabaseManager
from app.models import Part
from app.ui.part_dialog import PartDialog
from app.ui.theme import ThemeSpec, get_active_theme
from app.ui.widgets import SectionCard


class ScanTab(QWidget):
    """Dedicated scan station supporting Lookup, Stock-In, and Stock-Out."""

    inventory_changed = Signal()
    send_to_bill_requested = Signal(str)
    send_part_to_bill_requested = Signal(int)
    serial_connect_requested = Signal(str, int)
    serial_disconnect_requested = Signal()
    camera_start_requested = Signal(int)
    camera_stop_requested = Signal()

    def __init__(self, db: DatabaseManager, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.db = db
        self._current_part: Part | None = None
        self._serial_connected = False
        self._camera_running = False
        self._build_ui()
        self.refresh_devices()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        # Primary scan input card
        scan_card = SectionCard(
            "Scanner Input",
            "Works automatically with USB barcode guns (Keyboard Wedge), Serial COM, or Webcam",
        )

        mode_row = QHBoxLayout()
        mode_row.setSpacing(12)
        mode_lbl = QLabel("Mode:")
        mode_lbl.setProperty("textRole", "secondary")
        mode_lbl.setStyleSheet("font-weight: 600;")
        mode_row.addWidget(mode_lbl)

        self.mode_group = QButtonGroup(self)
        self.radio_lookup = QRadioButton("Lookup Only")
        self.radio_stock_in = QRadioButton("Stock In (+)")
        self.radio_stock_out = QRadioButton("Stock Out (-)")
        self.radio_lookup.setChecked(True)
        for rb in (self.radio_lookup, self.radio_stock_in, self.radio_stock_out):
            self.mode_group.addButton(rb)
            mode_row.addWidget(rb)

        mode_row.addSpacing(14)
        mode_row.addWidget(QLabel("Step Qty:"))
        self.step_qty_spin = QSpinBox()
        self.step_qty_spin.setRange(1, 1000)
        self.step_qty_spin.setValue(1)
        self.step_qty_spin.setMinimumWidth(80)
        mode_row.addWidget(self.step_qty_spin)

        mode_row.addSpacing(10)
        self.auto_add_cb = QCheckBox("Prompt to add unknown barcode")
        self.auto_add_cb.setChecked(True)
        mode_row.addWidget(self.auto_add_cb)
        mode_row.addStretch()
        scan_card.body_layout.addLayout(mode_row)

        input_row = QHBoxLayout()
        input_row.setSpacing(10)
        self.barcode_input = QLineEdit()
        self.barcode_input.setProperty("is_barcode_input", True)
        self.barcode_input.setPlaceholderText(
            "Scan barcode or type part number and press Enter..."
        )
        self.barcode_input.setMinimumHeight(40)
        self.barcode_input.setStyleSheet("font-size: 14px; font-weight: 500; padding: 4px 12px;")
        self.barcode_input.returnPressed.connect(self._submit_input_box)

        submit_btn = QPushButton("Process Scan")
        submit_btn.setProperty("variant", "primary")
        submit_btn.setMinimumHeight(40)
        submit_btn.clicked.connect(self._submit_input_box)

        input_row.addWidget(self.barcode_input, 1)
        input_row.addWidget(submit_btn)
        scan_card.body_layout.addLayout(input_row)
        layout.addWidget(scan_card)

        # Device connections row
        hw_row = QHBoxLayout()
        hw_row.setSpacing(14)

        serial_card = SectionCard("USB Serial / COM Scanner")
        self.serial_status_lbl = QLabel("Disconnected")
        self.serial_status_lbl.setProperty("textRole", "muted")
        self.serial_status_lbl.setStyleSheet("font-size: 11.5px; font-weight: 600;")
        serial_card.add_header_widget(self.serial_status_lbl)

        serial_controls = QHBoxLayout()
        serial_controls.setSpacing(8)
        self.serial_port_combo = QComboBox()
        self.baud_combo = QComboBox()
        self.baud_combo.addItems(["9600", "19200", "38400", "57600", "115200"])
        self.baud_combo.setCurrentText(self.db.get_setting("serial_baudrate", "9600"))
        self.serial_refresh_btn = QPushButton("Refresh")
        self.serial_refresh_btn.clicked.connect(self.refresh_serial_ports)
        self.serial_toggle_btn = QPushButton("Connect")
        self.serial_toggle_btn.setProperty("variant", "primary")
        self.serial_toggle_btn.clicked.connect(self._toggle_serial)
        serial_controls.addWidget(self.serial_port_combo, 1)
        serial_controls.addWidget(self.baud_combo)
        serial_controls.addWidget(self.serial_refresh_btn)
        serial_controls.addWidget(self.serial_toggle_btn)
        serial_card.body_layout.addLayout(serial_controls)

        cam_card = SectionCard("Webcam / Camera Scanner")
        self.cam_status_lbl = QLabel("Off")
        self.cam_status_lbl.setProperty("textRole", "muted")
        self.cam_status_lbl.setStyleSheet("font-size: 11.5px; font-weight: 600;")
        cam_card.add_header_widget(self.cam_status_lbl)

        cam_controls = QHBoxLayout()
        cam_controls.setSpacing(8)
        self.cam_combo = QComboBox()
        self.cam_refresh_btn = QPushButton("Detect")
        self.cam_refresh_btn.clicked.connect(self.refresh_cameras)
        self.cam_toggle_btn = QPushButton("Start Camera")
        self.cam_toggle_btn.setProperty("variant", "primary")
        self.cam_toggle_btn.clicked.connect(self._toggle_camera)
        cam_controls.addWidget(self.cam_combo, 1)
        cam_controls.addWidget(self.cam_refresh_btn)
        cam_controls.addWidget(self.cam_toggle_btn)
        cam_card.body_layout.addLayout(cam_controls)

        hw_row.addWidget(serial_card, 1)
        hw_row.addWidget(cam_card, 1)
        layout.addLayout(hw_row)

        # Lower split: Left = Last Scanned + Log, Right = Live Camera
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(10)

        left_widget = QWidget()
        left_layout = QVBoxLayout(left_widget)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(12)

        item_card = SectionCard("Last Scanned Part")
        self.edit_part_btn = QPushButton("Edit Part")
        self.edit_part_btn.setEnabled(False)
        self.edit_part_btn.clicked.connect(self._edit_current_part)
        self.add_to_bill_btn = QPushButton("Add to Bill")
        self.add_to_bill_btn.setProperty("variant", "success")
        self.add_to_bill_btn.setEnabled(False)
        self.add_to_bill_btn.clicked.connect(self._send_current_to_bill)
        item_card.add_header_widget(self.edit_part_btn)
        item_card.add_header_widget(self.add_to_bill_btn)

        self.part_title_lbl = QLabel("Waiting for scan...")
        self.part_title_lbl.setProperty("textRole", "heading")
        self.part_title_lbl.setStyleSheet("font-size: 16px; font-weight: 700;")
        self.part_meta_lbl = QLabel("Scan any spare part barcode to view stock, pricing, and rack location.")
        self.part_meta_lbl.setWordWrap(True)
        self.part_meta_lbl.setProperty("textRole", "secondary")
        self.part_meta_lbl.setStyleSheet("font-size: 12.5px; line-height: 1.4;")
        item_card.body_layout.addWidget(self.part_title_lbl)
        item_card.body_layout.addWidget(self.part_meta_lbl)
        left_layout.addWidget(item_card)

        log_card = SectionCard("Session Scan Log")
        self.scan_log_table = QTableWidget(0, 5)
        self.scan_log_table.setHorizontalHeaderLabels(
            ["Time", "Source", "Barcode", "Result / Part", "Stock"]
        )
        self.scan_log_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.scan_log_table.verticalHeader().setVisible(False)
        self.scan_log_table.verticalHeader().setDefaultSectionSize(32)
        self.scan_log_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.scan_log_table.setAlternatingRowColors(True)
        log_card.body_layout.addWidget(self.scan_log_table, 1)
        left_layout.addWidget(log_card, 1)

        cam_preview_card = SectionCard("Live Camera Feed")
        self.camera_preview = QLabel(
            "Camera preview is off.\nClick 'Start Camera' above to scan barcodes with your webcam."
        )
        self.camera_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.camera_preview.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored
        )
        self.camera_preview.setMinimumSize(340, 260)
        self.camera_preview.setStyleSheet(
            "background:#111827; color:#9CA3AF; border-radius:8px; padding:14px; font-size:12px;"
        )
        cam_preview_card.body_layout.addWidget(self.camera_preview, 1)

        splitter.addWidget(left_widget)
        splitter.addWidget(cam_preview_card)
        splitter.setSizes([600, 400])
        layout.addWidget(splitter, 1)

    def refresh_devices(self, refresh_ports: bool = True) -> None:
        if refresh_ports or self.serial_port_combo.count() == 0:
            self.refresh_serial_ports()
        else:
            saved_port = self.db.get_setting("serial_port", "")
            if saved_port:
                if self.serial_port_combo.findData(saved_port) < 0:
                    self.serial_port_combo.addItem(f"{saved_port} (Disconnected)", saved_port)
                idx = self.serial_port_combo.findData(saved_port)
                if idx >= 0:
                    self.serial_port_combo.setCurrentIndex(idx)
        self.cam_combo.clear()
        saved_idx = int(self.db.get_setting("camera_index", "0") or 0)
        for idx in sorted({0, 1, saved_idx}):
            self.cam_combo.addItem(f"Camera #{idx}", idx)
        pos = self.cam_combo.findData(saved_idx)
        if pos >= 0:
            self.cam_combo.setCurrentIndex(pos)

    def refresh_serial_ports(self) -> None:
        current = self.serial_port_combo.currentData() or self.db.get_setting("serial_port", "")
        self.serial_port_combo.clear()
        ports = list_serial_ports()
        if not ports:
            if current:
                self.serial_port_combo.addItem(f"{current} (Disconnected)", current)
            else:
                self.serial_port_combo.addItem("No COM ports detected", "")
            return
        for p in ports:
            self.serial_port_combo.addItem(f"{p['device']} - {p['description']}", p["device"])
        if current:
            if self.serial_port_combo.findData(current) < 0:
                self.serial_port_combo.addItem(f"{current} (Disconnected)", current)
            idx = self.serial_port_combo.findData(current)
            if idx >= 0:
                self.serial_port_combo.setCurrentIndex(idx)

    def refresh_cameras(self) -> None:
        self.cam_combo.clear()
        cams = list_available_cameras(4)
        if not cams:
            self.cam_combo.addItem("Camera #0 (default)", 0)
        else:
            for idx in cams:
                self.cam_combo.addItem(f"Camera #{idx}", idx)
        saved_idx = int(self.db.get_setting("camera_index", "0") or 0)
        pos = self.cam_combo.findData(saved_idx)
        if pos >= 0:
            self.cam_combo.setCurrentIndex(pos)

    def _toggle_serial(self) -> None:
        if self._serial_connected:
            self.serial_disconnect_requested.emit()
        else:
            port = self.serial_port_combo.currentData()
            if not port:
                QMessageBox.information(self, "No Port", "No COM port selected or detected.")
                return
            baud = int(self.baud_combo.currentText())
            self.serial_connect_requested.emit(port, baud)

    def _toggle_camera(self) -> None:
        if self._camera_running:
            self.camera_stop_requested.emit()
        else:
            cam_idx = self.cam_combo.currentData()
            self.camera_start_requested.emit(int(cam_idx if cam_idx is not None else 0))

    def apply_theme(self, theme: ThemeSpec) -> None:
        self.serial_status_lbl.setStyleSheet(
            f"color:{theme.success_text if self._serial_connected else theme.text_muted}; font-weight:600; font-size:11.5px;"
        )
        self.cam_status_lbl.setStyleSheet(
            f"color:{theme.success_text if self._camera_running else theme.text_muted}; font-weight:600; font-size:11.5px;"
        )

    def set_serial_status(self, connected: bool, message: str) -> None:
        self._serial_connected = connected
        self.serial_toggle_btn.setText("Disconnect" if connected else "Connect")
        self.serial_toggle_btn.setProperty("variant", "danger" if connected else "primary")
        self.serial_toggle_btn.style().unpolish(self.serial_toggle_btn)
        self.serial_toggle_btn.style().polish(self.serial_toggle_btn)
        self.serial_status_lbl.setText(message)
        t = get_active_theme()
        self.serial_status_lbl.setStyleSheet(
            f"color:{t.success_text if connected else t.text_muted}; font-weight:600; font-size:11.5px;"
        )

    def set_camera_status(self, active: bool, message: str) -> None:
        self._camera_running = active
        self.cam_toggle_btn.setText("Stop Camera" if active else "Start Camera")
        self.cam_toggle_btn.setProperty("variant", "danger" if active else "primary")
        self.cam_toggle_btn.style().unpolish(self.cam_toggle_btn)
        self.cam_toggle_btn.style().polish(self.cam_toggle_btn)
        self.cam_status_lbl.setText(message)
        t = get_active_theme()
        self.cam_status_lbl.setStyleSheet(
            f"color:{t.success_text if active else t.text_muted}; font-weight:600; font-size:11.5px;"
        )
        if not active:
            self.camera_preview.setPixmap(QPixmap())
            self.camera_preview.setText(
                "Camera preview is off.\nClick 'Start Camera' above to scan barcodes with your webcam."
            )

    def update_camera_frame(self, qimg: QImage) -> None:
        if not self._camera_running:
            return
        pix = QPixmap.fromImage(qimg).scaled(
            self.camera_preview.size(),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.camera_preview.setPixmap(pix)

    def _submit_input_box(self) -> None:
        code = normalize_scanned_barcode(self.barcode_input.text())
        self.barcode_input.clear()
        if code:
            self.handle_barcode(code, source="keyboard")

    def handle_barcode(self, code: str, source: str = "scanner") -> None:
        cleaned = normalize_scanned_barcode(code)
        if not cleaned:
            return

        part = self.db.get_part_by_barcode(cleaned)
        if part is None:
            self._current_part = None
            self.edit_part_btn.setEnabled(False)
            self.add_to_bill_btn.setEnabled(False)
            self.part_title_lbl.setText(f"Unknown Barcode: {cleaned}")
            self.part_meta_lbl.setText("No matching spare part found in inventory.")
            self._append_log(source, cleaned, "Not Found", "-")

            if self.auto_add_cb.isChecked():
                reply = QMessageBox.question(
                    self,
                    "Unknown Barcode",
                    f"Barcode '{cleaned}' is not in inventory.\nAdd it as a new spare part now?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                )
                if reply == QMessageBox.StandardButton.Yes:
                    dlg = PartDialog(self.db, prefill_barcode=cleaned, parent=self)
                    if dlg.exec() and dlg.saved_part_id is not None:
                        part = self.db.get_part_by_id(dlg.saved_part_id)
                        self.inventory_changed.emit()
                        if part:
                            self._display_part(part, f"Added ({source})")
                            self._append_log(
                                source, cleaned, f"{part.name} [Added]", str(part.quantity)
                            )
            return

        step = self.step_qty_spin.value()
        note_action = "Lookup"
        try:
            if self.radio_stock_in.isChecked() and part.id is not None:
                part = self.db.adjust_stock(
                    part.id,
                    step,
                    movement_type="IN",
                    reference=f"SCAN_{source.upper()}",
                    note=f"Quick scan stock-in (+{step})",
                )
                note_action = f"Stock In +{step}"
                self.inventory_changed.emit()
            elif self.radio_stock_out.isChecked() and part.id is not None:
                part = self.db.adjust_stock(
                    part.id,
                    -step,
                    movement_type="OUT",
                    reference=f"SCAN_{source.upper()}",
                    note=f"Quick scan stock-out (-{step})",
                )
                note_action = f"Stock Out -{step}"
                self.inventory_changed.emit()
        except ValueError as exc:
            QMessageBox.warning(self, "Stock Error", str(exc))
            self._append_log(source, cleaned, f"{part.name} (Stock error)", str(part.quantity))
            self._display_part(part, "Stock Error")
            return

        self._display_part(part, note_action)
        self._append_log(source, cleaned, f"{part.name} [{note_action}]", str(part.quantity))

    def _display_part(self, part: Part, action_label: str) -> None:
        self._current_part = part
        self.edit_part_btn.setEnabled(True)
        self.add_to_bill_btn.setEnabled(part.quantity > 0)
        currency = self.db.get_setting("currency_symbol", "₹")
        low_tag = "  [LOW STOCK]" if part.is_low_stock else ""
        self.part_title_lbl.setText(f"{part.name}{low_tag}")
        self.part_meta_lbl.setText(
            f"Action: {action_label}\n"
            f"Barcode: {part.barcode or '-'}   •   Part No: {part.part_number or '-'}\n"
            f"Brand: {part.brand or '-'}   •   Category: {part.category}\n"
            f"Vehicle: {part.vehicle_compatibility or '-'}   •   Rack/Bin: {part.rack_location or '-'}\n"
            f"MRP: {currency}{part.effective_mrp:.2f}   •   Sell Price: {currency}{part.selling_price:.2f}   •   Buy Cost: {currency}{part.cost_price:.2f}   •   In Stock: {part.quantity} (Min {part.min_stock})"
        )

    def _append_log(self, source: str, barcode: str, result: str, stock: str) -> None:
        self.scan_log_table.insertRow(0)
        now = datetime.now().strftime("%H:%M:%S")
        for c, val in enumerate((now, source, barcode, result, stock)):
            item = QTableWidgetItem(val)
            if "Not Found" in result and c == 3:
                item.setForeground(QColor("#DC2626"))
            self.scan_log_table.setItem(0, c, item)
        if self.scan_log_table.rowCount() > 100:
            self.scan_log_table.removeRow(100)

    def _edit_current_part(self) -> None:
        if self._current_part is None:
            return
        dlg = PartDialog(self.db, part=self._current_part, parent=self)
        if dlg.exec() and dlg.saved_part_id is not None:
            updated = self.db.get_part_by_id(dlg.saved_part_id)
            if updated:
                self._display_part(updated, "Edited")
            self.inventory_changed.emit()

    def refresh_current_part(self) -> None:
        if self._current_part is None or self._current_part.id is None:
            return
        latest = self.db.get_part_by_id(self._current_part.id)
        if latest is None:
            self._current_part = None
            self.edit_part_btn.setEnabled(False)
            self.add_to_bill_btn.setEnabled(False)
            self.part_title_lbl.setText("Selected part was deleted")
            self.part_meta_lbl.setText("This item is no longer present in inventory.")
            return
        self._display_part(latest, "Updated")

    def _send_current_to_bill(self) -> None:
        if self._current_part is not None and self._current_part.id is not None:
            self.send_part_to_bill_requested.emit(self._current_part.id)
        elif self._current_part and (self._current_part.barcode or self._current_part.part_number):
            self.send_to_bill_requested.emit(
                self._current_part.barcode or self._current_part.part_number
            )
