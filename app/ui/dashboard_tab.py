"""Redesigned Dashboard page showing store KPIs, password-protected profit reset, and alerts."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.database import DatabaseManager
from app.ui.theme import ThemeSpec, get_active_theme
from app.ui.widgets import SectionCard, StatTile


class DashboardTab(QWidget):
    """Store overview page for SS AUTO SPARE PARTS."""

    password_configured = Signal()
    profit_reset_completed = Signal()

    def __init__(self, db: DatabaseManager, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.db = db
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        # Action strip
        top_bar = QHBoxLayout()
        summary_hint = QLabel("Live snapshot of inventory health, sales, and today's profit margin")
        summary_hint.setProperty("textRole", "muted")
        summary_hint.setStyleSheet("font-size: 12px;")

        self.reset_history_btn = QPushButton("Reset Log")
        self.reset_history_btn.clicked.connect(self._show_reset_history)

        self.reset_profit_btn = QPushButton("Reset Today's Profit")
        self.reset_profit_btn.setProperty("variant", "warning")
        self.reset_profit_btn.setToolTip(
            "Password-protected reset for Today's Profit (useful after testing)"
        )
        self.reset_profit_btn.clicked.connect(self._on_reset_profit_clicked)

        refresh_btn = QPushButton("Refresh")
        refresh_btn.clicked.connect(self.refresh)

        top_bar.addWidget(summary_hint)
        top_bar.addStretch()
        top_bar.addWidget(self.reset_history_btn)
        top_bar.addWidget(self.reset_profit_btn)
        top_bar.addWidget(refresh_btn)
        layout.addLayout(top_bar)

        # 5-column Stat Tiles
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(12)
        self.card_skus = StatTile("TOTAL PART SKUS", "#2563EB")
        self.card_value = StatTile("STOCK VALUE (COST)", "#0D9488")
        self.card_low = StatTile("LOW-STOCK ALERTS", "#DC2626")
        self.card_sales = StatTile("TODAY'S SALES", "#7C3AED")
        self.card_profit = StatTile("TODAY'S PROFIT", "#059669")
        for card in (
            self.card_skus,
            self.card_value,
            self.card_low,
            self.card_sales,
            self.card_profit,
        ):
            kpi_row.addWidget(card, 1)
        layout.addLayout(kpi_row)

        # Lower split cards
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(10)

        low_card = SectionCard(
            "Low-Stock Reorder List",
            "Items at or below their minimum stock threshold",
        )
        self.low_badge = QLabel("0 items")
        self._apply_badge_theme(get_active_theme())
        low_card.add_header_widget(self.low_badge)

        self.low_table = QTableWidget(0, 6)
        self.low_table.setHorizontalHeaderLabels(
            ["Barcode", "Part No.", "Part Name", "Rack", "Qty", "Min"]
        )
        self.low_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.low_table.verticalHeader().setVisible(False)
        self.low_table.verticalHeader().setDefaultSectionSize(34)
        self.low_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.low_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.low_table.setAlternatingRowColors(True)
        low_card.body_layout.addWidget(self.low_table)

        mov_card = SectionCard(
            "Recent Stock Activity",
            "Latest stock-in, stock-out, and sales deductions",
        )
        self.mov_table = QTableWidget(0, 6)
        self.mov_table.setHorizontalHeaderLabels(
            ["Date / Time", "Part Name", "Type", "Delta", "After", "Ref"]
        )
        self.mov_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.mov_table.setColumnWidth(0, 148)
        self.mov_table.verticalHeader().setVisible(False)
        self.mov_table.verticalHeader().setDefaultSectionSize(34)
        self.mov_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.mov_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.mov_table.setAlternatingRowColors(True)
        mov_card.body_layout.addWidget(self.mov_table)

        splitter.addWidget(low_card)
        splitter.addWidget(mov_card)
        splitter.setSizes([520, 520])
        layout.addWidget(splitter, 1)

    def _apply_badge_theme(self, t: ThemeSpec) -> None:
        self.low_badge.setStyleSheet(
            f"background:{t.danger_bg}; color:{t.danger}; border:1px solid {t.danger_border}; "
            "border-radius:10px; padding:2px 10px; font-size:11px; font-weight:600;"
        )

    def apply_theme(self, theme: ThemeSpec) -> None:
        self._apply_badge_theme(theme)
        self.refresh()

    def refresh(self) -> None:
        t = get_active_theme()
        self._apply_badge_theme(t)
        settings = self.db.get_settings()
        currency = settings.get("currency_symbol", "₹")
        summary = self.db.get_dashboard_summary()

        self.card_skus.set_value(
            f"{summary['total_skus']}",
            f"{summary['total_units']} units in stock",
        )
        self.card_value.set_value(
            f"{currency}{summary['total_cost_value']:,.2f}",
            f"Retail: {currency}{summary['total_retail_value']:,.2f}",
        )
        low_count = int(summary["low_stock_count"])
        self.card_low.set_value(
            f"{low_count}",
            "Needs restocking" if low_count > 0 else "All stock healthy",
            value_color=t.danger if low_count > 0 else t.success,
        )
        self.card_sales.set_value(
            f"{currency}{summary['today_sales']:,.2f}",
            f"{summary['today_invoices']} invoice(s) today",
        )
        profit_val = float(summary["today_profit"])
        reset_at = str(summary.get("profit_reset_at") or "")
        profit_sub = (
            f"Since reset at {reset_at[11:]}"
            if reset_at
            else "Net sales minus purchase cost"
        )
        self.card_profit.set_value(
            f"{currency}{profit_val:,.2f}",
            profit_sub,
            value_color=t.success if profit_val >= 0 else t.danger,
        )

        low_parts = self.db.list_parts(low_stock_only=True)
        self.low_badge.setText(f"{len(low_parts)} item(s)")
        self.low_badge.setVisible(len(low_parts) > 0)
        self.low_table.setRowCount(len(low_parts))
        for r, part in enumerate(low_parts):
            vals = [
                part.barcode or "-",
                part.part_number or "-",
                part.name,
                part.rack_location or "-",
                str(part.quantity),
                str(part.min_stock),
            ]
            for c, val in enumerate(vals):
                item = QTableWidgetItem(val)
                if c == 4:
                    item.setForeground(QColor(t.danger))
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                elif c == 5:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.low_table.setItem(r, c, item)

        movements = self.db.get_recent_movements(limit=40)
        self.mov_table.setRowCount(len(movements))
        for r, mov in enumerate(movements):
            delta_str = f"+{mov.quantity_change}" if mov.quantity_change > 0 else str(mov.quantity_change)
            vals = [
                mov.created_at,
                mov.part_name,
                mov.movement_type,
                delta_str,
                str(mov.quantity_after),
                mov.reference or "-",
            ]
            for c, val in enumerate(vals):
                item = QTableWidgetItem(val)
                if c == 3:
                    color = t.success if mov.quantity_change > 0 else t.danger
                    item.setForeground(QColor(color))
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                elif c == 4:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.mov_table.setItem(r, c, item)

    def _prompt_create_password(self) -> bool:
        while True:
            dlg = QDialog(self)
            dlg.setWindowTitle("Set Profit Reset Password")
            dlg.setMinimumWidth(420)
            layout = QVBoxLayout(dlg)
            layout.setContentsMargins(20, 18, 20, 18)
            layout.setSpacing(12)

            info = QLabel(
                "No Profit Reset password has been configured yet.\n"
                "Create a password (min 4 characters) to protect Today's Profit resets."
            )
            info.setWordWrap(True)
            info.setProperty("textRole", "secondary")
            layout.addWidget(info)

            form = QFormLayout()
            form.setVerticalSpacing(10)
            pw1 = QLineEdit()
            pw1.setEchoMode(QLineEdit.EchoMode.Password)
            pw2 = QLineEdit()
            pw2.setEchoMode(QLineEdit.EchoMode.Password)
            form.addRow("New Password:", pw1)
            form.addRow("Confirm Password:", pw2)
            layout.addLayout(form)

            buttons = QDialogButtonBox(
                QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
            )
            buttons.accepted.connect(dlg.accept)
            buttons.rejected.connect(dlg.reject)
            layout.addWidget(buttons)

            if dlg.exec() != QDialog.DialogCode.Accepted:
                return False
            if pw1.text() != pw2.text():
                QMessageBox.warning(self, "Mismatch", "Passwords do not match.")
                continue
            try:
                self.db.set_profit_reset_password(pw1.text())
            except ValueError as exc:
                QMessageBox.warning(self, "Invalid Password", str(exc))
                continue
            self.password_configured.emit()
            return True

    def _on_reset_profit_clicked(self) -> None:
        if not self.db.has_profit_reset_password():
            if not self._prompt_create_password():
                return

        dlg = QDialog(self)
        dlg.setWindowTitle("Reset Today's Profit")
        dlg.setMinimumWidth(420)
        layout = QVBoxLayout(dlg)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)

        warn = QLabel(
            "Enter the Profit Reset password to zero out Today's Profit counter.\n"
            "All invoices and inventory stay untouched, and the reset is logged."
        )
        warn.setWordWrap(True)
        warn.setProperty("textRole", "secondary")
        layout.addWidget(warn)

        form = QFormLayout()
        form.setVerticalSpacing(10)
        pw_edit = QLineEdit()
        pw_edit.setEchoMode(QLineEdit.EchoMode.Password)
        pw_edit.setPlaceholderText("Enter profit reset password")
        note_edit = QLineEdit()
        note_edit.setPlaceholderText("Optional reason (e.g. Cleared test sales)")
        form.addRow("Password:", pw_edit)
        form.addRow("Note:", note_edit)
        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        layout.addWidget(buttons)

        if dlg.exec() != QDialog.DialogCode.Accepted:
            return

        try:
            prev_profit = self.db.reset_todays_profit(pw_edit.text(), note_edit.text())
        except ValueError as exc:
            QMessageBox.warning(self, "Reset Denied", str(exc))
            return

        self.refresh()
        self.profit_reset_completed.emit()
        currency = self.db.get_setting("currency_symbol", "₹")
        QMessageBox.information(
            self,
            "Today's Profit Reset",
            f"Today's profit has been reset to {currency}0.00.\n"
            f"Previous today's profit logged: {currency}{prev_profit:,.2f}",
        )

    def _show_reset_history(self) -> None:
        records = self.db.get_profit_reset_history(limit=30)
        currency = self.db.get_setting("currency_symbol", "₹")

        dlg = QDialog(self)
        dlg.setWindowTitle("Profit Reset Audit History")
        dlg.resize(580, 360)
        layout = QVBoxLayout(dlg)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        table = QTableWidget(len(records), 3)
        table.setHorizontalHeaderLabels(["Reset Timestamp", "Previous Profit", "Note"])
        table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setDefaultSectionSize(32)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        for r, rec in enumerate(records):
            table.setItem(r, 0, QTableWidgetItem(rec.reset_at))
            amt_item = QTableWidgetItem(f"{currency}{rec.previous_profit:,.2f}")
            amt_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            table.setItem(r, 1, amt_item)
            table.setItem(r, 2, QTableWidgetItem(rec.note or "-"))
        layout.addWidget(table)

        close_btn = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close_btn.rejected.connect(dlg.reject)
        close_btn.accepted.connect(dlg.accept)
        layout.addWidget(close_btn)
        dlg.exec()
