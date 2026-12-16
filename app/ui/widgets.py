"""Reusable modern UI components for SS AUTO SPARE PARTS."""

from __future__ import annotations

from app.ui.theme import ThemeSpec, get_active_theme
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.ui.theme import ThemeSpec, get_active_theme


class SectionCard(QFrame):
    """Elevated clean white card with a crisp header row and content layout."""

    def __init__(
        self,
        title: str = "",
        subtitle: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("SectionCard")

        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(16, 14, 16, 16)
        self._root.setSpacing(12)

        self.header_layout = QHBoxLayout()
        self.header_layout.setContentsMargins(0, 0, 0, 0)
        self.header_layout.setSpacing(8)

        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(2)
        self.title_lbl = QLabel(title)
        self.title_lbl.setProperty("textRole", "title")
        title_col.addWidget(self.title_lbl)

        self.subtitle_lbl = QLabel(subtitle)
        self.subtitle_lbl.setProperty("textRole", "muted")
        self.subtitle_lbl.setStyleSheet("font-size: 11.5px;")
        self.subtitle_lbl.setVisible(bool(subtitle))
        title_col.addWidget(self.subtitle_lbl)

        self.header_layout.addLayout(title_col, 1)

        if title:
            self._root.addLayout(self.header_layout)
            divider = QFrame()
            divider.setFrameShape(QFrame.Shape.HLine)
            divider.setProperty("frameRole", "divider")
            self._root.addWidget(divider)

        self.body_layout = QVBoxLayout()
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(10)
        self._root.addLayout(self.body_layout, 1)

    def add_header_widget(self, widget: QWidget) -> None:
        self.header_layout.addWidget(widget)


class StatTile(QFrame):
    """Refined metric card with top accent indicator and clean typography."""

    def __init__(
        self,
        title: str,
        accent: str = "#2563EB",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("StatTile")
        self._accent = accent

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(6)

        top_row = QHBoxLayout()
        top_row.setSpacing(8)
        dot = QFrame()
        dot.setFixedSize(8, 8)
        dot.setStyleSheet(f"background-color: {accent}; border-radius: 4px;")
        self.title_label = QLabel(title)
        self.title_label.setProperty("textRole", "muted")
        self.title_label.setStyleSheet("font-size: 12px; font-weight: 600;")
        top_row.addWidget(dot)
        top_row.addWidget(self.title_label)
        top_row.addStretch()
        layout.addLayout(top_row)

        self._custom_value_color: str | None = None
        t = get_active_theme()
        self.value_label = QLabel("0")
        self.value_label.setStyleSheet(f"color: {t.text_primary}; font-size: 22px; font-weight: 700;")
        self.sub_label = QLabel("")
        self.sub_label.setProperty("textRole", "muted")
        self.sub_label.setStyleSheet("font-size: 11.5px;")
        self.sub_label.setWordWrap(True)
        layout.addWidget(self.value_label)
        layout.addWidget(self.sub_label)

    def set_value(
        self,
        value: str,
        subtitle: str = "",
        value_color: str | None = None,
    ) -> None:
        self._custom_value_color = value_color
        resolved = value_color or get_active_theme().text_primary
        self.value_label.setText(value)
        self.value_label.setStyleSheet(f"color: {resolved}; font-size: 22px; font-weight: 700;")
        self.sub_label.setText(subtitle)

    def apply_theme(self, theme: ThemeSpec) -> None:
        resolved = self._custom_value_color or theme.text_primary
        self.value_label.setStyleSheet(f"color: {resolved}; font-size: 22px; font-weight: 700;")


class ConfirmDangerDialog(QDialog):
    """
    Two-step destructive confirmation dialog.

    Requires checking an explicit acknowledgement box and keeps Cancel focused
    by default so the user cannot trigger deletion accidentally.
    """

    def __init__(
        self,
        title: str,
        headline: str,
        details: str,
        checkbox_text: str,
        confirm_label: str = "Yes, Clear Permanently",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(440)
        self.setModal(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)

        t = get_active_theme()
        banner = QFrame()
        banner.setObjectName("DangerBanner")
        banner.setStyleSheet(
            f"QFrame#DangerBanner {{ background-color: {t.danger_bg}; border: 1px solid {t.danger_border}; border-radius: 8px; padding: 10px; }}"
        )
        banner_layout = QVBoxLayout(banner)
        banner_layout.setSpacing(4)
        head_lbl = QLabel(headline)
        head_lbl.setStyleSheet(f"color: {t.danger_heading}; font-size: 14px; font-weight: 700;")
        head_lbl.setWordWrap(True)
        det_lbl = QLabel(details)
        det_lbl.setStyleSheet(f"color: {t.danger_detail}; font-size: 12px;")
        det_lbl.setWordWrap(True)
        banner_layout.addWidget(head_lbl)
        banner_layout.addWidget(det_lbl)
        layout.addWidget(banner)

        self.confirm_cb = QCheckBox(checkbox_text)
        self.confirm_cb.setStyleSheet(f"font-weight: 600; color: {t.text_primary};")
        layout.addWidget(self.confirm_cb)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setDefault(True)
        self.cancel_btn.setAutoDefault(True)
        self.cancel_btn.clicked.connect(self.reject)

        self.proceed_btn = QPushButton(confirm_label)
        self.proceed_btn.setProperty("variant", "danger-solid")
        self.proceed_btn.setEnabled(False)
        self.proceed_btn.setAutoDefault(False)
        self.proceed_btn.clicked.connect(self.accept)

        self.confirm_cb.toggled.connect(self.proceed_btn.setEnabled)

        btn_row.addWidget(self.cancel_btn)
        btn_row.addWidget(self.proceed_btn)
        layout.addLayout(btn_row)
        self.cancel_btn.setFocus()
