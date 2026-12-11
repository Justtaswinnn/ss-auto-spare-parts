"""Modern visual design system, custom vector icons, and app icon generator."""

from __future__ import annotations

from pathlib import Path
import struct

from PySide6.QtCore import QByteArray, QDir, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer

from app.config import ASSETS_DIR, DATA_DIR

# Crisp vector app icon: precision automotive gear + barcode bars on charcoal badge
APP_ICON_SVG = """
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#1E293B"/>
      <stop offset="100%" stop-color="#0F172A"/>
    </linearGradient>
    <linearGradient id="accent" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#3B82F6"/>
      <stop offset="100%" stop-color="#1D4ED8"/>
    </linearGradient>
  </defs>
  <rect x="12" y="12" width="232" height="232" rx="52" fill="url(#bg)"/>
  <rect x="14" y="14" width="228" height="228" rx="50" fill="none" stroke="#334155" stroke-width="4"/>

  <!-- Precision gear silhouette -->
  <g transform="translate(128,118)" fill="url(#accent)">
    <path d="M-16,-78 L16,-78 L22,-58 A60,60 0 0,1 40,-48 L58,-58 L76,-34 L61,-18 A60,60 0 0,1 66,4 L84,14 L76,44 L55,44 A60,60 0 0,1 41,59 L47,79 L18,90 L5,72 A60,60 0 0,1 -16,72 L-29,90 L-58,79 L-52,59 A60,60 0 0,1 -66,44 L-87,44 L-95,14 L-77,4 A60,60 0 0,1 -72,-18 L-87,-34 L-69,-58 L-51,-48 A60,60 0 0,1 -33,-58 L-27,-78 Z" transform="scale(0.88)"/>
    <circle cx="0" cy="0" r="34" fill="#0F172A"/>
    <circle cx="0" cy="0" r="24" fill="none" stroke="#F59E0B" stroke-width="6"/>
  </g>

  <!-- Barcode scan strip along lower badge -->
  <rect x="48" y="182" width="160" height="36" rx="8" fill="#F8FAFC"/>
  <rect x="62" y="189" width="6" height="22" fill="#0F172A"/>
  <rect x="72" y="189" width="3" height="22" fill="#0F172A"/>
  <rect x="80" y="189" width="8" height="22" fill="#0F172A"/>
  <rect x="93" y="189" width="4" height="22" fill="#0F172A"/>
  <rect x="102" y="189" width="9" height="22" fill="#0F172A"/>
  <rect x="116" y="189" width="3" height="22" fill="#0F172A"/>
  <rect x="124" y="189" width="6" height="22" fill="#0F172A"/>
  <rect x="135" y="189" width="10" height="22" fill="#0F172A"/>
  <rect x="150" y="189" width="4" height="22" fill="#0F172A"/>
  <rect x="159" y="189" width="7" height="22" fill="#0F172A"/>
  <rect x="171" y="189" width="3" height="22" fill="#0F172A"/>
  <rect x="179" y="189" width="9" height="22" fill="#0F172A"/>
  <!-- Red laser scan line -->
  <rect x="54" y="199" width="148" height="3" rx="1.5" fill="#EF4444"/>
</svg>
"""

NAV_ICONS: dict[str, str] = {
    "dashboard": '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
    "inventory": '<path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z"/><path d="m3.3 7 8.7 5 8.7-5"/><path d="M12 22V12"/>',
    "scan": '<path d="M3 7V5a2 2 0 0 1 2-2h2"/><path d="M17 3h2a2 2 0 0 1 2 2v2"/><path d="M21 17v2a2 2 0 0 1-2 2h-2"/><path d="M7 21H5a2 2 0 0 1-2-2v-2"/><path d="M7 8v8"/><path d="M11 8v8"/><path d="M15 8v8"/><path d="M17 8v8"/>',
    "billing": '<path d="M4 2v20l2-1 2 1 2-1 2 1 2-1 2 1 2-1 2 1V2l-2 1-2-1-2 1-2-1-2 1-2-1-2 1Z"/><path d="M8 7h8"/><path d="M8 11h8"/><path d="M8 15h5"/>',
    "sync": '<path d="M17.5 19H9a7 7 0 1 1 6.71-9h1.79a4.5 4.5 0 1 1 0 9Z"/>',
    "updates": '<path d="M21 12a9 9 0 0 0-9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/><path d="M3 12a9 9 0 0 0 9 9 9.75 9.75 0 0 0 6.74-2.74L21 16"/><path d="M16 16h5v5"/>',
    "settings": '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1 0 2.83 2 2 0 0 1-2.83 0l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83 0 2 2 0 0 1 0-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 0-2.83 2 2 0 0 1 2.83 0l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 0 2 2 0 0 1 0 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1Z"/>',
}


def make_blue_dot_icon(size: int = 12, color: str = "#2563EB") -> QIcon:
    """Render a crisp anti-aliased blue indicator dot icon."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    margin = max(1.0, size * 0.14)
    painter.setPen(QPen(QColor("#93C5FD"), max(0.8, size * 0.08)))
    painter.setBrush(QColor(color))
    painter.drawEllipse(QRectF(margin, margin, size - margin * 2, size - margin * 2))
    painter.end()
    return QIcon(pixmap)


def make_svg_icon(
    svg_inner: str,
    color: str = "#94A3B8",
    size: int = 20,
    badge_dot: bool = False,
) -> QIcon:
    """Render a crisp Lucide-style 24x24 SVG icon into a QIcon with optional blue notification dot."""
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" '
        f'viewBox="0 0 24 24" fill="none" stroke="{color}" '
        f'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
        f"{svg_inner}</svg>"
    )
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    renderer.render(painter, QRectF(0, 0, size, size))
    if badge_dot:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        dot_d = max(6.0, size * 0.38)
        painter.setPen(QPen(QColor("#111827"), 1.3))
        painter.setBrush(QColor("#3B82F6"))
        painter.drawEllipse(QRectF(size - dot_d - 0.5, 0.5, dot_d, dot_d))
    painter.end()
    return QIcon(pixmap)


def get_brand_pixmap(size: int = 40) -> QPixmap:
    """Render the custom store icon SVG to a high-DPI QPixmap."""
    renderer = QSvgRenderer(QByteArray(APP_ICON_SVG.encode("utf-8")))
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    renderer.render(painter, QRectF(0, 0, size, size))
    painter.end()
    return pixmap


def get_brand_icon() -> QIcon:
    """Build a multi-size QIcon from the vector app icon (or bundled .ico)."""
    ico_path = ASSETS_DIR / "app_icon.ico"
    if ico_path.is_file():
        icon = QIcon(str(ico_path))
        if not icon.isNull():
            return icon
    icon = QIcon()
    for sz in (16, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(get_brand_pixmap(sz))
    return icon


def generate_icon_assets(target_dir: Path | None = None) -> tuple[Path, Path]:
    """
    Generate assets/app_icon.png and a multi-resolution Windows assets/app_icon.ico
    using Qt's SVG renderer and PNG-in-ICO framing.
    """
    out_dir = Path(target_dir) if target_dir else (Path(__file__).resolve().parent.parent.parent / "assets")
    out_dir.mkdir(parents=True, exist_ok=True)
    png_path = out_dir / "app_icon.png"
    ico_path = out_dir / "app_icon.ico"

    renderer = QSvgRenderer(QByteArray(APP_ICON_SVG.encode("utf-8")))
    sizes = [16, 24, 32, 48, 64, 128, 256]
    png_blobs: list[tuple[int, bytes]] = []

    for sz in sizes:
        img = QImage(sz, sz, QImage.Format.Format_RGBA8888)
        img.fill(Qt.GlobalColor.transparent)
        painter = QPainter(img)
        renderer.render(painter, QRectF(0, 0, sz, sz))
        painter.end()

        from PySide6.QtCore import QBuffer, QIODevice

        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        img.save(buf, "PNG")
        data = bytes(buf.data())
        buf.close()
        png_blobs.append((sz, data))
        if sz == 256:
            png_path.write_bytes(data)

    # Assemble standard Windows ICO header + PNG directory entries
    header = struct.pack("<HHH", 0, 1, len(png_blobs))
    offset = 6 + 16 * len(png_blobs)
    entries = []
    payloads = []
    for sz, blob in png_blobs:
        dim = 0 if sz >= 256 else sz
        entries.append(struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(blob), offset))
        payloads.append(blob)
        offset += len(blob)

    ico_path.write_bytes(header + b"".join(entries) + b"".join(payloads))
    generate_indicator_assets(out_dir)
    return png_path, ico_path


def generate_indicator_assets(target_dir: Path | None = None) -> tuple[Path, Path]:
    """Generate crisp @2x PNG checkmark and radio-dot indicator icons for QSS."""
    out_dir = (
        Path(target_dir)
        if target_dir
        else (Path(__file__).resolve().parent.parent.parent / "assets")
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    check_path = out_dir / "checkbox_check.png"
    radio_path = out_dir / "radio_dot.png"

    check_img = QImage(32, 32, QImage.Format.Format_ARGB32_Premultiplied)
    check_img.fill(Qt.GlobalColor.transparent)
    p = QPainter(check_img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(
        QColor("#FFFFFF"),
        3.6,
        Qt.PenStyle.SolidLine,
        Qt.PenCapStyle.RoundCap,
        Qt.PenJoinStyle.RoundJoin,
    )
    p.setPen(pen)
    p.drawLine(8, 17, 13, 22)
    p.drawLine(13, 22, 24, 10)
    p.end()
    check_img.save(str(check_path), "PNG")

    radio_img = QImage(32, 32, QImage.Format.Format_ARGB32_Premultiplied)
    radio_img.fill(Qt.GlobalColor.transparent)
    rp = QPainter(radio_img)
    rp.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    rp.setPen(Qt.PenStyle.NoPen)
    rp.setBrush(QColor("#FFFFFF"))
    rp.drawEllipse(QRectF(10.0, 10.0, 12.0, 12.0))
    rp.end()
    radio_img.save(str(radio_path), "PNG")

    return check_path, radio_path


def ensure_ui_assets() -> Path:
    """Register the 'ui:' QDir search path so QSS indicator icons resolve reliably."""
    if (ASSETS_DIR / "checkbox_check.png").is_file() and (ASSETS_DIR / "radio_dot.png").is_file():
        asset_root = ASSETS_DIR
    else:
        asset_root = DATA_DIR / "ui_assets"
        if not (asset_root / "checkbox_check.png").is_file() or not (asset_root / "radio_dot.png").is_file():
            generate_indicator_assets(asset_root)
    existing = QDir.searchPaths("ui")
    resolved = str(asset_root)
    if resolved not in existing:
        QDir.addSearchPath("ui", resolved)
    return asset_root


ensure_ui_assets()


APP_STYLESHEET = """
QMainWindow, QWidget {
    background-color: #F3F4F6;
    color: #111827;
    font-family: "Segoe UI", sans-serif;
    font-size: 10pt;
}

/* Sidebar */
QFrame#Sidebar {
    background-color: #111827;
    border-right: 1px solid #1F2937;
}
QLabel#BrandTitle {
    color: #F9FAFB;
    font-size: 13.5px;
    font-weight: 700;
    background: transparent;
}
QLabel#BrandSub {
    color: #9CA3AF;
    font-size: 11px;
    background: transparent;
}
QPushButton#NavButton {
    background: transparent;
    color: #D1D5DB;
    border: none;
    border-radius: 8px;
    text-align: left;
    padding: 9px 14px;
    font-size: 13px;
    font-weight: 500;
    min-height: 22px;
}
QPushButton#NavButton:hover {
    background-color: #1F2937;
    color: #FFFFFF;
}
QPushButton#NavButton:checked {
    background-color: #2563EB;
    color: #FFFFFF;
    font-weight: 600;
}

/* Header bar */
QFrame#TopBar {
    background-color: #FFFFFF;
    border-bottom: 1px solid #E5E7EB;
}
QLabel#PageTitle {
    color: #111827;
    font-size: 17px;
    font-weight: 700;
    background: transparent;
}
QLabel#PageSub {
    color: #6B7280;
    font-size: 11.5px;
    background: transparent;
}

/* Elevated clean cards */
QFrame#SectionCard {
    background-color: #FFFFFF;
    border: 1px solid #E5E7EB;
    border-radius: 10px;
}
QFrame#StatTile {
    background-color: #FFFFFF;
    border: 1px solid #E5E7EB;
    border-radius: 10px;
}

/* Inputs */
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {
    background-color: #FFFFFF;
    color: #111827;
    border: 1px solid #D1D5DB;
    border-radius: 7px;
    min-height: 30px;
    padding: 2px 10px;
}
QLineEdit:hover, QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover {
    border-color: #9CA3AF;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QTextEdit:focus {
    border: 1.5px solid #2563EB;
}
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled {
    background-color: #F3F4F6;
    color: #9CA3AF;
}
QTextEdit {
    background-color: #FFFFFF;
    color: #111827;
    border: 1px solid #D1D5DB;
    border-radius: 7px;
    padding: 6px 10px;
}
QComboBox::drop-down {
    border: none;
    width: 24px;
}

/* Buttons */
QPushButton {
    background-color: #FFFFFF;
    color: #374151;
    border: 1px solid #D1D5DB;
    border-radius: 7px;
    min-height: 30px;
    padding: 4px 14px;
    font-weight: 500;
}
QPushButton:hover {
    background-color: #F9FAFB;
    border-color: #9CA3AF;
}
QPushButton:pressed {
    background-color: #F3F4F6;
}
QPushButton:disabled {
    color: #9CA3AF;
    background-color: #F3F4F6;
    border-color: #E5E7EB;
}
QPushButton[variant="primary"] {
    background-color: #2563EB;
    color: #FFFFFF;
    border: 1px solid #2563EB;
    font-weight: 600;
}
QPushButton[variant="primary"]:hover {
    background-color: #1D4ED8;
    border-color: #1D4ED8;
}
QPushButton[variant="success"] {
    background-color: #059669;
    color: #FFFFFF;
    border: 1px solid #059669;
    font-weight: 600;
}
QPushButton[variant="success"]:hover {
    background-color: #047857;
    border-color: #047857;
}
QPushButton[variant="warning"] {
    background-color: #FFFBEB;
    color: #B45309;
    border: 1px solid #FCD34D;
    font-weight: 600;
}
QPushButton[variant="warning"]:hover {
    background-color: #FEF3C7;
}
QPushButton[variant="danger"] {
    background-color: #FEF2F2;
    color: #DC2626;
    border: 1px solid #FCA5A5;
    font-weight: 600;
}
QPushButton[variant="danger"]:hover {
    background-color: #FEE2E2;
    border-color: #F87171;
}
QPushButton[variant="danger-solid"] {
    background-color: #DC2626;
    color: #FFFFFF;
    border: 1px solid #DC2626;
    font-weight: 600;
}
QPushButton[variant="danger-solid"]:hover {
    background-color: #B91C1C;
}

/* Tables */
QTableWidget {
    background-color: #FFFFFF;
    alternate-background-color: #F9FAFB;
    border: 1px solid #E5E7EB;
    border-radius: 8px;
    gridline-color: #F3F4F6;
    selection-background-color: #EFF6FF;
    selection-color: #1E40AF;
    outline: none;
}
QTableWidget::item {
    padding: 4px 8px;
}
QHeaderView::section {
    background-color: #F9FAFB;
    color: #4B5563;
    font-weight: 600;
    font-size: 11.5px;
    padding: 8px 10px;
    border: none;
    border-bottom: 1px solid #E5E7EB;
}

/* Checkboxes & Radio buttons */
QCheckBox, QRadioButton {
    background: transparent;
    spacing: 8px;
    color: #374151;
}
QCheckBox:disabled, QRadioButton:disabled {
    color: #9CA3AF;
}
QCheckBox::indicator, QTableWidget::indicator, QAbstractItemView::indicator {
    width: 16px;
    height: 16px;
    border: 2px solid #4B5563;
    border-radius: 4px;
    background-color: #FFFFFF;
}
QCheckBox::indicator:hover, QTableWidget::indicator:hover, QAbstractItemView::indicator:hover {
    border-color: #2563EB;
    background-color: #EFF6FF;
}
QCheckBox::indicator:checked, QTableWidget::indicator:checked, QAbstractItemView::indicator:checked {
    background-color: #2563EB;
    border: 2px solid #1D4ED8;
    image: url(ui:checkbox_check.png);
}
QCheckBox::indicator:checked:hover, QTableWidget::indicator:checked:hover, QAbstractItemView::indicator:checked:hover {
    background-color: #1D4ED8;
    border-color: #1E40AF;
}
QCheckBox::indicator:disabled, QTableWidget::indicator:disabled, QAbstractItemView::indicator:disabled {
    border-color: #CBD5E1;
    background-color: #F3F4F6;
}
QCheckBox::indicator:checked:disabled, QTableWidget::indicator:checked:disabled, QAbstractItemView::indicator:checked:disabled {
    background-color: #93C5FD;
    border-color: #93C5FD;
    image: url(ui:checkbox_check.png);
}
QRadioButton::indicator {
    width: 16px;
    height: 16px;
    border: 2px solid #4B5563;
    border-radius: 10px;
    background-color: #FFFFFF;
}
QRadioButton::indicator:hover {
    border-color: #2563EB;
    background-color: #EFF6FF;
}
QRadioButton::indicator:checked {
    background-color: #2563EB;
    border: 2px solid #1D4ED8;
    image: url(ui:radio_dot.png);
}
QRadioButton::indicator:checked:hover {
    background-color: #1D4ED8;
    border-color: #1E40AF;
}
QRadioButton::indicator:disabled {
    border-color: #CBD5E1;
    background-color: #F3F4F6;
}
QLabel {
    background: transparent;
}
QScrollArea {
    background: transparent;
    border: none;
}
QStatusBar {
    background-color: #FFFFFF;
    border-top: 1px solid #E5E7EB;
    color: #6B7280;
    font-size: 11.5px;
}
"""
