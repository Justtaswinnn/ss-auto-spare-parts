"""Redesigned Settings, Security & Backup page for SS AUTO SPARE PARTS."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtPrintSupport import QPrinterInfo
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app.barcode_service import list_serial_ports
from app.config import BACKUP_DIR
from app.database import DatabaseManager
from app.receipt_printer import PAPER_FORMATS
from app.ui.theme import DEFAULT_THEME_ID, THEMES, ThemeSpec, get_active_theme, get_theme
from app.ui.widgets import SectionCard


class _ThemeOptionCard(QFrame):
    """Clickable preview card representing one selectable application theme."""

    clicked = Signal(str)

    def __init__(self, spec: ThemeSpec, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.spec = spec
        self.theme_id = spec.theme_id
        self.setProperty("themeCard", "true")
        self.setProperty("selected", "false")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(112)

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)

        # Mini UI color swatch bar (sidebar + canvas + surface card + accent strip)
        swatch = QFrame()
        swatch.setFixedHeight(28)
        swatch.setStyleSheet(
            f"background-color: {spec.app_bg}; border: 1px solid {spec.border}; border-radius: 6px;"
        )
        sw_layout = QHBoxLayout(swatch)
        sw_layout.setContentsMargins(0, 0, 4, 0)
        sw_layout.setSpacing(6)

        sw_side = QFrame()
        sw_side.setFixedWidth(20)
        sw_side.setStyleSheet(
            f"background-color: {spec.sidebar_bg}; border: none; "
            "border-top-left-radius: 5px; border-bottom-left-radius: 5px;"
        )
        sw_card = QFrame()
        sw_card.setStyleSheet(
            f"background-color: {spec.card_bg}; border: 1px solid {spec.border}; "
            "border-radius: 4px; margin-top: 4px; margin-bottom: 4px;"
        )
        sw_card_layout = QHBoxLayout(sw_card)
        sw_card_layout.setContentsMargins(5, 3, 5, 3)
        sw_accent = QFrame()
        sw_accent.setFixedSize(26, 8)
        sw_accent.setStyleSheet(
            f"background-color: {spec.accent}; border: none; border-radius: 3px;"
        )
        sw_dot = QFrame()
        sw_dot.setFixedSize(8, 8)
        sw_dot.setStyleSheet(
            f"background-color: {spec.success}; border: none; border-radius: 4px;"
        )
        sw_card_layout.addWidget(sw_accent)
        sw_card_layout.addStretch()
        sw_card_layout.addWidget(sw_dot)

        sw_layout.addWidget(sw_side)
        sw_layout.addWidget(sw_card, 1)
        root.addWidget(swatch)

        top_row = QHBoxLayout()
        top_row.setSpacing(6)
        self.name_lbl = QLabel(spec.name)
        self.name_lbl.setProperty("textRole", "heading")
        self.name_lbl.setStyleSheet("font-size: 13px; font-weight: 700;")
        self.apply_btn = QPushButton("Apply")
        self.apply_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.apply_btn.setMinimumHeight(24)
        self.apply_btn.setStyleSheet("min-height: 22px; padding: 2px 10px; font-size: 11px;")
        self.apply_btn.clicked.connect(lambda: self.clicked.emit(self.theme_id))
        top_row.addWidget(self.name_lbl, 1)
        top_row.addWidget(self.apply_btn)
        root.addLayout(top_row)

        self.desc_lbl = QLabel(spec.description)
        self.desc_lbl.setWordWrap(True)
        self.desc_lbl.setProperty("textRole", "muted")
        self.desc_lbl.setStyleSheet("font-size: 11px;")
        root.addWidget(self.desc_lbl)

    def set_selected(self, selected: bool) -> None:
        self.setProperty("selected", "true" if selected else "false")
        self.apply_btn.setText("Active" if selected else "Apply")
        self.apply_btn.setProperty("variant", "primary" if selected else "")
        for w in (self, self.apply_btn):
            w.style().unpolish(w)
            w.style().polish(w)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.theme_id)
        super().mousePressEvent(event)


class SettingsTab(QWidget):
    """Configure appearance theme, store details, scanner preferences, profit password, and backups."""

    settings_saved = Signal()
    password_updated = Signal()
    theme_changed = Signal(str)

    def __init__(self, db: DatabaseManager, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.db = db
        self._settings_snapshot: dict[str, str] = {}
        self._selected_theme_id: str = DEFAULT_THEME_ID
        self._theme_cards: dict[str, _ThemeOptionCard] = {}
        self.known_printers: list[QPrinterInfo] = []
        self._build_ui()
        self.load_settings(refresh_hardware=True)

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 8, 12)
        layout.setSpacing(14)

        # Appearance & Themes card
        themes_card = SectionCard(
            "Appearance && Themes",
            "Choose a color theme for the workspace — applies immediately across all tabs",
        )
        themes_grid = QGridLayout()
        themes_grid.setSpacing(10)
        for idx, (theme_id, spec) in enumerate(THEMES.items()):
            card = _ThemeOptionCard(spec)
            card.clicked.connect(self._on_theme_card_clicked)
            self._theme_cards[theme_id] = card
            themes_grid.addWidget(card, idx // 3, idx % 3)
        for col in range(3):
            themes_grid.setColumnStretch(col, 1)
        themes_card.body_layout.addLayout(themes_grid)
        layout.addWidget(themes_card)

        # Store details card
        store_card = SectionCard("Store Details && Tax", "Shown on printed and PDF customer receipts")
        store_form = QFormLayout()
        store_form.setVerticalSpacing(12)
        store_form.setHorizontalSpacing(16)
        store_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.store_name_edit = QLineEdit()
        self.store_address_edit = QLineEdit()
        self.store_phone_edit = QLineEdit()
        self.store_gstin_edit = QLineEdit()
        self.currency_edit = QLineEdit()
        self.currency_edit.setMaximumWidth(100)
        self.tax_spin = QDoubleSpinBox()
        self.tax_spin.setRange(0.0, 100.0)
        self.tax_spin.setDecimals(2)
        self.tax_spin.setSuffix(" %")
        self.tax_spin.setMinimumWidth(140)
        self.footer_edit = QLineEdit()
        self.bill_title_edit = QLineEdit()
        self.bill_title_edit.setPlaceholderText("e.g. TAX INVOICE, CASH MEMO, RETAIL BILL")
        self.show_bill_title_cb = QCheckBox(
            "Show bill header title (Tax Invoice) under store name"
        )
        self.show_bill_title_cb.toggled.connect(self.bill_title_edit.setEnabled)
        self.terms_edit = QLineEdit()
        self.terms_edit.setPlaceholderText("Optional terms shown at bottom of bill")
        self.paper_size_combo = QComboBox()
        for key, fmt in PAPER_FORMATS.items():
            self.paper_size_combo.addItem(fmt.label, key)
        self.a5_on_a4_cb = QCheckBox(
            "Print A5 bill on A4 paper (keep A5 size, do not stretch across whole A4 sheet)"
        )
        self.a5_on_a4_cb.setToolTip(
            "Keep checked when printing A5 bills onto A4 paper sheets (e.g. Epson/HP/Canon A4 trays) "
            "so the bill stays A5-sized instead of stretching over the full page. Uncheck only when loading cut A5 sheets."
        )
        self.paper_size_combo.currentIndexChanged.connect(self._sync_a5_on_a4_state)
        self.printer_combo = QComboBox()
        self.show_actual_cb = QCheckBox(
            "Show MRP alongside Selling Amount on bills"
        )

        store_form.addRow("Store Name:", self.store_name_edit)
        store_form.addRow("Address:", self.store_address_edit)
        store_form.addRow("Phone:", self.store_phone_edit)
        store_form.addRow("GSTIN / Tax ID:", self.store_gstin_edit)
        store_form.addRow("Currency Symbol:", self.currency_edit)
        store_form.addRow("Default Tax / GST:", self.tax_spin)
        store_form.addRow("Bill Header Title:", self.bill_title_edit)
        store_form.addRow(self.show_bill_title_cb)
        store_form.addRow("Default Paper Size:", self.paper_size_combo)
        store_form.addRow("", self.a5_on_a4_cb)
        store_form.addRow("Default Printer:", self.printer_combo)
        store_form.addRow("Bill Terms:", self.terms_edit)
        store_form.addRow("Receipt Footer:", self.footer_edit)
        store_form.addRow(self.show_actual_cb)
        store_card.body_layout.addLayout(store_form)

        save_btn = QPushButton("Save Store && Scanner Settings")
        save_btn.setProperty("variant", "primary")
        save_btn.clicked.connect(self.save_settings)
        store_card.add_header_widget(save_btn)
        layout.addWidget(store_card)

        # Scanner preferences card
        scanner_card = SectionCard("Barcode Scanner Preferences", "Defaults for USB Wedge, Serial COM, and Camera")
        scanner_form = QFormLayout()
        scanner_form.setVerticalSpacing(12)
        scanner_form.setHorizontalSpacing(16)
        scanner_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.wedge_global_cb = QCheckBox("Enable global USB keyboard-wedge capture across pages")
        self.beep_cb = QCheckBox("Play confirmation beep on successful scan")
        self.serial_port_combo = QComboBox()
        self.serial_baud_combo = QComboBox()
        self.serial_baud_combo.addItems(["9600", "19200", "38400", "57600", "115200"])
        self.serial_auto_cb = QCheckBox("Auto-connect serial COM scanner on app startup")
        self.cam_idx_spin = QSpinBox()
        self.cam_idx_spin.setRange(0, 10)
        self.cam_idx_spin.setMinimumWidth(110)

        scanner_form.addRow(self.wedge_global_cb)
        scanner_form.addRow(self.beep_cb)
        scanner_form.addRow("Default COM Port:", self.serial_port_combo)
        scanner_form.addRow("Default Baudrate:", self.serial_baud_combo)
        scanner_form.addRow(self.serial_auto_cb)
        scanner_form.addRow("Default Camera Index:", self.cam_idx_spin)
        scanner_card.body_layout.addLayout(scanner_form)
        layout.addWidget(scanner_card)

        # Security card
        security_card = SectionCard(
            "Today's Profit Reset Password",
            "Protects the Dashboard profit reset button from unauthorized resets",
        )
        security_form = QFormLayout()
        security_form.setVerticalSpacing(12)
        security_form.setHorizontalSpacing(16)
        security_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.pw_status_lbl = QLabel()
        self.current_pw_edit = QLineEdit()
        self.current_pw_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.current_pw_edit.setPlaceholderText("Required only when changing an existing password")
        self.new_pw_edit = QLineEdit()
        self.new_pw_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.new_pw_edit.setPlaceholderText("Minimum 4 characters")
        self.confirm_pw_edit = QLineEdit()
        self.confirm_pw_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.confirm_pw_edit.setPlaceholderText("Re-enter new password")
        self.set_pw_btn = QPushButton("Set / Update Password")
        self.set_pw_btn.setProperty("variant", "warning")
        self.set_pw_btn.clicked.connect(self._update_profit_password)
        security_card.add_header_widget(self.set_pw_btn)

        security_form.addRow("Status:", self.pw_status_lbl)
        security_form.addRow("Current Password:", self.current_pw_edit)
        security_form.addRow("New Password:", self.new_pw_edit)
        security_form.addRow("Confirm Password:", self.confirm_pw_edit)
        security_card.body_layout.addLayout(security_form)
        layout.addWidget(security_card)

        # Database backup card
        backup_card = SectionCard("Database Backup && Restore", f"Live database: {self.db.db_path}")
        backup_row = QHBoxLayout()
        backup_btn = QPushButton("Create Backup Now")
        backup_btn.setProperty("variant", "primary")
        backup_btn.clicked.connect(self._backup_db)
        restore_btn = QPushButton("Restore from Backup...")
        restore_btn.clicked.connect(self._restore_db)
        backup_row.addWidget(backup_btn)
        backup_row.addWidget(restore_btn)
        backup_row.addStretch()
        backup_card.body_layout.addLayout(backup_row)
        layout.addWidget(backup_card)
        layout.addStretch()

        scroll.setWidget(container)
        outer.addWidget(scroll)

    def load_settings(self, refresh_hardware: bool = False) -> None:
        s = self.db.get_settings()
        self.store_name_edit.setText(s.get("store_name", "SS AUTO SPARE PARTS"))
        self.store_address_edit.setText(s.get("store_address", ""))
        self.store_phone_edit.setText(s.get("store_phone", ""))
        self.store_gstin_edit.setText(s.get("store_gstin", ""))
        self.currency_edit.setText(s.get("currency_symbol", "₹"))
        self.tax_spin.setValue(float(s.get("tax_percent", "18.0") or 0.0))
        self.bill_title_edit.setText(s.get("receipt_bill_title", "TAX INVOICE"))
        show_bill_title = s.get("receipt_show_bill_title", "1") != "0"
        self.show_bill_title_cb.setChecked(show_bill_title)
        self.bill_title_edit.setEnabled(show_bill_title)
        self.terms_edit.setText(s.get("receipt_terms", ""))
        self.footer_edit.setText(s.get("receipt_footer", ""))
        self.show_actual_cb.setChecked(s.get("receipt_show_actual_amount", "1") != "0")

        paper_idx = self.paper_size_combo.findData(s.get("receipt_paper_size", "A5"))
        self.paper_size_combo.setCurrentIndex(paper_idx if paper_idx >= 0 else 0)
        self.a5_on_a4_cb.setChecked(s.get("receipt_a5_on_a4", "1") != "0")
        self._sync_a5_on_a4_state()

        if refresh_hardware or self.printer_combo.count() == 0:
            self.known_printers = list(QPrinterInfo.availablePrinters())
            self.printer_combo.clear()
            self.printer_combo.addItem("(System Default)", "")
            for p_info in self.known_printers:
                pname = p_info.printerName()
                self.printer_combo.addItem(pname, pname)
        saved_printer = s.get("receipt_default_printer", "")
        if saved_printer and self.printer_combo.findData(saved_printer) < 0:
            self.printer_combo.addItem(f"{saved_printer} (Offline / Saved)", saved_printer)
        pr_idx = self.printer_combo.findData(saved_printer)
        if pr_idx >= 0:
            self.printer_combo.setCurrentIndex(pr_idx)

        self.wedge_global_cb.setChecked(s.get("wedge_global_capture", "1") == "1")
        self.beep_cb.setChecked(s.get("beep_on_scan", "1") == "1")
        self.serial_auto_cb.setChecked(s.get("serial_autoconnect", "0") == "1")
        self.serial_baud_combo.setCurrentText(s.get("serial_baudrate", "9600"))
        self.cam_idx_spin.setValue(int(s.get("camera_index", "0") or 0))

        if refresh_hardware or self.serial_port_combo.count() == 0:
            self.serial_port_combo.clear()
            self.serial_port_combo.addItem("(None)", "")
            for port in list_serial_ports():
                self.serial_port_combo.addItem(f"{port['device']} - {port['description']}", port["device"])
        saved_port = s.get("serial_port", "")
        if saved_port and self.serial_port_combo.findData(saved_port) < 0:
            self.serial_port_combo.addItem(f"{saved_port} (Disconnected / Saved)", saved_port)
        idx = self.serial_port_combo.findData(saved_port)
        if idx >= 0:
            self.serial_port_combo.setCurrentIndex(idx)

        self._selected_theme_id = get_theme(s.get("app_theme", DEFAULT_THEME_ID)).theme_id
        self._sync_theme_card_selection()
        self.refresh_password_status()
        self._settings_snapshot = self._raw_form_state()

    def _sync_a5_on_a4_state(self) -> None:
        self.a5_on_a4_cb.setEnabled(str(self.paper_size_combo.currentData() or "A5") == "A5")

    def _sync_theme_card_selection(self) -> None:
        for tid, card in self._theme_cards.items():
            card.set_selected(tid == self._selected_theme_id)

    def _on_theme_card_clicked(self, theme_id: str) -> None:
        resolved = get_theme(theme_id).theme_id
        self._selected_theme_id = resolved
        self._sync_theme_card_selection()
        self.db.update_settings({"app_theme": resolved})
        if self._settings_snapshot:
            self._settings_snapshot["app_theme"] = resolved
        self.theme_changed.emit(resolved)

    def apply_theme(self, theme: ThemeSpec | None = None) -> None:
        """Refresh status indicator colors when application theme changes."""
        self.refresh_password_status(theme=theme)

    def _raw_form_state(self) -> dict[str, str]:
        return {
            "app_theme": self._selected_theme_id,
            "store_name": self.store_name_edit.text(),
            "store_address": self.store_address_edit.text(),
            "store_phone": self.store_phone_edit.text(),
            "store_gstin": self.store_gstin_edit.text(),
            "currency_symbol": self.currency_edit.text(),
            "tax_percent": f"{self.tax_spin.value():.2f}",
            "receipt_bill_title": self.bill_title_edit.text(),
            "receipt_show_bill_title": "1" if self.show_bill_title_cb.isChecked() else "0",
            "receipt_paper_size": str(self.paper_size_combo.currentData() or "A5"),
            "receipt_a5_on_a4": "1" if self.a5_on_a4_cb.isChecked() else "0",
            "receipt_default_printer": str(self.printer_combo.currentData() or ""),
            "receipt_terms": self.terms_edit.text(),
            "receipt_footer": self.footer_edit.text(),
            "receipt_show_actual_amount": "1" if self.show_actual_cb.isChecked() else "0",
            "wedge_global_capture": "1" if self.wedge_global_cb.isChecked() else "0",
            "beep_on_scan": "1" if self.beep_cb.isChecked() else "0",
            "serial_port": str(self.serial_port_combo.currentData() or ""),
            "serial_baudrate": self.serial_baud_combo.currentText(),
            "serial_autoconnect": "1" if self.serial_auto_cb.isChecked() else "0",
            "camera_index": str(self.cam_idx_spin.value()),
        }

    def has_unsaved_changes(self) -> bool:
        return bool(self._settings_snapshot) and self._raw_form_state() != self._settings_snapshot

    def refresh_password_status(self, theme: ThemeSpec | None = None) -> None:
        t = theme or get_active_theme()
        has_pw = self.db.has_profit_reset_password()
        if has_pw:
            self.pw_status_lbl.setText("Configured (required before resetting Today's Profit)")
            self.pw_status_lbl.setStyleSheet(f"color: {t.success_text}; font-weight: 600;")
            self.current_pw_edit.setEnabled(True)
        else:
            self.pw_status_lbl.setText("Not set yet — configure a password below")
            self.pw_status_lbl.setStyleSheet(f"color: {t.warning}; font-weight: 600;")
            self.current_pw_edit.setEnabled(False)
            self.current_pw_edit.clear()

    def _update_profit_password(self) -> None:
        new_pw = self.new_pw_edit.text()
        confirm_pw = self.confirm_pw_edit.text()
        if new_pw != confirm_pw:
            QMessageBox.warning(self, "Password Mismatch", "New password and confirmation do not match.")
            return
        try:
            self.db.set_profit_reset_password(
                new_pw,
                current_password=self.current_pw_edit.text() if self.db.has_profit_reset_password() else None,
            )
        except ValueError as exc:
            QMessageBox.warning(self, "Password Error", str(exc))
            return

        self.current_pw_edit.clear()
        self.new_pw_edit.clear()
        self.confirm_pw_edit.clear()
        self.refresh_password_status()
        self.password_updated.emit()
        QMessageBox.information(self, "Password Updated", "Profit Reset password has been saved securely.")

    def save_settings(self) -> None:
        updates = {
            "app_theme": self._selected_theme_id,
            "store_name": self.store_name_edit.text().strip() or "SS AUTO SPARE PARTS",
            "store_address": self.store_address_edit.text().strip(),
            "store_phone": self.store_phone_edit.text().strip(),
            "store_gstin": self.store_gstin_edit.text().strip(),
            "currency_symbol": self.currency_edit.text().strip() or "₹",
            "tax_percent": f"{self.tax_spin.value():.2f}",
            "receipt_bill_title": self.bill_title_edit.text().strip() or "TAX INVOICE",
            "receipt_show_bill_title": "1" if self.show_bill_title_cb.isChecked() else "0",
            "receipt_paper_size": str(self.paper_size_combo.currentData() or "A5"),
            "receipt_a5_on_a4": "1" if self.a5_on_a4_cb.isChecked() else "0",
            "receipt_default_printer": str(self.printer_combo.currentData() or ""),
            "receipt_terms": self.terms_edit.text().strip(),
            "receipt_footer": self.footer_edit.text().strip(),
            "receipt_show_actual_amount": "1" if self.show_actual_cb.isChecked() else "0",
            "wedge_global_capture": "1" if self.wedge_global_cb.isChecked() else "0",
            "beep_on_scan": "1" if self.beep_cb.isChecked() else "0",
            "serial_port": str(self.serial_port_combo.currentData() or ""),
            "serial_baudrate": self.serial_baud_combo.currentText(),
            "serial_autoconnect": "1" if self.serial_auto_cb.isChecked() else "0",
            "camera_index": str(self.cam_idx_spin.value()),
        }
        self.db.update_settings(updates)
        self._settings_snapshot = self._raw_form_state()
        self.settings_saved.emit()
        QMessageBox.information(self, "Settings Saved", "Store and scanner settings have been updated.")

    def _backup_db(self) -> None:
        try:
            path = self.db.backup_database()
            QMessageBox.information(self, "Backup Created", f"Database backed up to:\n{path}")
        except Exception as exc:
            QMessageBox.critical(self, "Backup Failed", f"Could not create backup:\n{exc}")

    def _restore_db(self) -> None:
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Select Database Backup",
            str(BACKUP_DIR),
            "SQLite Databases (*.db)",
        )
        if not file_path:
            return
        reply = QMessageBox.question(
            self,
            "Confirm Restore",
            "Restoring a backup will overwrite current data (a safety backup will be taken first).\nContinue?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            try:
                self.db.restore_database(file_path)
            except Exception as exc:
                QMessageBox.critical(self, "Restore Failed", f"Could not restore database:\n{exc}")
                return
            self.load_settings()
            self.theme_changed.emit(self._selected_theme_id)
            self.settings_saved.emit()
            QMessageBox.information(self, "Restored", "Database restored successfully.")
