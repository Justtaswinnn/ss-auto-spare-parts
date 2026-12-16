"""Modern visual design system, custom vector icons, and app icon generator."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import struct
import sys

from PySide6.QtCore import QByteArray, QDir, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPalette, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication, QWidget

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


def make_blue_dot_icon(
    size: int = 12,
    color: str = "#2563EB",
    border_color: str = "#93C5FD",
) -> QIcon:
    """Render a crisp anti-aliased indicator dot icon."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    margin = max(1.0, size * 0.14)
    painter.setPen(QPen(QColor(border_color), max(0.8, size * 0.08)))
    painter.setBrush(QColor(color))
    painter.drawEllipse(QRectF(margin, margin, size - margin * 2, size - margin * 2))
    painter.end()
    return QIcon(pixmap)


_SVG_ICON_CACHE: dict[tuple, QIcon] = {}


def make_svg_icon(
    svg_inner: str,
    color: str = "#94A3B8",
    size: int = 20,
    badge_dot: bool = False,
    dot_color: str = "#3B82F6",
    dot_border: str = "#111827",
) -> QIcon:
    """Render a crisp Lucide-style 24x24 SVG icon into a QIcon with optional notification dot."""
    app = QApplication.instance()
    cache_key = (id(app), svg_inner, color, size, badge_dot, dot_color, dot_border)
    cached = _SVG_ICON_CACHE.get(cache_key)
    if cached is not None:
        return cached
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
        painter.setPen(QPen(QColor(dot_border), 1.3))
        painter.setBrush(QColor(dot_color))
        painter.drawEllipse(QRectF(size - dot_d - 0.5, 0.5, dot_d, dot_d))
    painter.end()
    icon = QIcon(pixmap)
    if app is not None:
        if len(_SVG_ICON_CACHE) > 256:
            _SVG_ICON_CACHE.clear()
        _SVG_ICON_CACHE[cache_key] = icon
    return icon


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


DEFAULT_THEME_ID = "classic_blue"


@dataclass(frozen=True)
class ThemeSpec:
    """Complete color palette and style tokens for an application theme."""

    theme_id: str
    name: str
    description: str
    is_dark: bool
    app_bg: str
    card_bg: str
    elevated_bg: str
    subtle_bg: str
    input_bg: str
    disabled_bg: str
    border: str
    input_border: str
    divider: str
    text_primary: str
    text_secondary: str
    text_muted: str
    sidebar_bg: str
    sidebar_hover: str
    sidebar_border: str
    sidebar_card_bg: str
    sidebar_card_border: str
    sidebar_text: str
    sidebar_brand: str
    sidebar_muted: str
    accent: str
    accent_hover: str
    accent_soft: str
    accent_soft_text: str
    accent_soft_border: str
    success: str
    success_hover: str
    success_text: str
    warning: str
    warning_bg: str
    warning_border: str
    warning_hover: str
    danger: str
    danger_bg: str
    danger_border: str
    danger_hover: str
    danger_heading: str
    danger_detail: str
    danger_solid: str
    danger_solid_hover: str


THEMES: dict[str, ThemeSpec] = {
    "classic_blue": ThemeSpec(
        theme_id="classic_blue",
        name="Workshop Light",
        description="Clean daylight cards with dark navy sidebar & cobalt accents",
        is_dark=False,
        app_bg="#F3F4F6",
        card_bg="#FFFFFF",
        elevated_bg="#FFFFFF",
        subtle_bg="#F9FAFB",
        input_bg="#FFFFFF",
        disabled_bg="#F3F4F6",
        border="#E5E7EB",
        input_border="#D1D5DB",
        divider="#F3F4F6",
        text_primary="#111827",
        text_secondary="#374151",
        text_muted="#6B7280",
        sidebar_bg="#111827",
        sidebar_hover="#1F2937",
        sidebar_border="#1F2937",
        sidebar_card_bg="#1F2937",
        sidebar_card_border="#374151",
        sidebar_text="#D1D5DB",
        sidebar_brand="#F9FAFB",
        sidebar_muted="#9CA3AF",
        accent="#2563EB",
        accent_hover="#1D4ED8",
        accent_soft="#EFF6FF",
        accent_soft_text="#1E40AF",
        accent_soft_border="#93C5FD",
        success="#059669",
        success_hover="#047857",
        success_text="#047857",
        warning="#B45309",
        warning_bg="#FFFBEB",
        warning_border="#FCD34D",
        warning_hover="#FEF3C7",
        danger="#DC2626",
        danger_bg="#FEF2F2",
        danger_border="#FCA5A5",
        danger_hover="#FEE2E2",
        danger_heading="#991B1B",
        danger_detail="#7F1D1D",
        danger_solid="#DC2626",
        danger_solid_hover="#B91C1C",
    ),
    "midnight_dark": ThemeSpec(
        theme_id="midnight_dark",
        name="Midnight Dark",
        description="Low-glare dark slate workspace built for dim counter lighting",
        is_dark=True,
        app_bg="#0B1120",
        card_bg="#111827",
        elevated_bg="#1E293B",
        subtle_bg="#162032",
        input_bg="#0F172A",
        disabled_bg="#1E293B",
        border="#1F2937",
        input_border="#334155",
        divider="#1F2937",
        text_primary="#F8FAFC",
        text_secondary="#CBD5E1",
        text_muted="#94A3B8",
        sidebar_bg="#060A14",
        sidebar_hover="#162033",
        sidebar_border="#1E293B",
        sidebar_card_bg="#0F172A",
        sidebar_card_border="#334155",
        sidebar_text="#CBD5E1",
        sidebar_brand="#F8FAFC",
        sidebar_muted="#94A3B8",
        accent="#3B82F6",
        accent_hover="#2563EB",
        accent_soft="#1E3A5F",
        accent_soft_text="#DBEAFE",
        accent_soft_border="#3B82F6",
        success="#10B981",
        success_hover="#059669",
        success_text="#34D399",
        warning="#FBBF24",
        warning_bg="#332509",
        warning_border="#92400E",
        warning_hover="#45320C",
        danger="#F87171",
        danger_bg="#3B1219",
        danger_border="#7F1D1D",
        danger_hover="#4C1620",
        danger_heading="#FCA5A5",
        danger_detail="#FECACA",
        danger_solid="#DC2626",
        danger_solid_hover="#B91C1C",
    ),
    "emerald_garage": ThemeSpec(
        theme_id="emerald_garage",
        name="Forest Emerald",
        description="Fresh daylight surface paired with deep forest sidebar & emerald highlights",
        is_dark=False,
        app_bg="#ECFDF5",
        card_bg="#FFFFFF",
        elevated_bg="#FFFFFF",
        subtle_bg="#F2FBF6",
        input_bg="#FFFFFF",
        disabled_bg="#E2F3EA",
        border="#D1E7DD",
        input_border="#B7D7C8",
        divider="#E6F4EC",
        text_primary="#0F172A",
        text_secondary="#334155",
        text_muted="#64748B",
        sidebar_bg="#064E3B",
        sidebar_hover="#065F46",
        sidebar_border="#047857",
        sidebar_card_bg="#065F46",
        sidebar_card_border="#047857",
        sidebar_text="#D1FAE5",
        sidebar_brand="#ECFDF5",
        sidebar_muted="#A7F3D0",
        accent="#059669",
        accent_hover="#047857",
        accent_soft="#D1FAE5",
        accent_soft_text="#065F46",
        accent_soft_border="#6EE7B7",
        success="#059669",
        success_hover="#047857",
        success_text="#047857",
        warning="#B45309",
        warning_bg="#FFFBEB",
        warning_border="#FCD34D",
        warning_hover="#FEF3C7",
        danger="#DC2626",
        danger_bg="#FEF2F2",
        danger_border="#FCA5A5",
        danger_hover="#FEE2E2",
        danger_heading="#991B1B",
        danger_detail="#7F1D1D",
        danger_solid="#DC2626",
        danger_solid_hover="#B91C1C",
    ),
    "amber_workshop": ThemeSpec(
        theme_id="amber_workshop",
        name="Amber Workshop",
        description="Warm ivory canvas with espresso charcoal sidebar & automotive amber accents",
        is_dark=False,
        app_bg="#FAF7F2",
        card_bg="#FFFFFF",
        elevated_bg="#FFFFFF",
        subtle_bg="#F5EFE6",
        input_bg="#FFFFFF",
        disabled_bg="#EFE9E0",
        border="#E7E0D6",
        input_border="#D6CFC4",
        divider="#F1ECE4",
        text_primary="#1C1917",
        text_secondary="#44403C",
        text_muted="#78716C",
        sidebar_bg="#1C1917",
        sidebar_hover="#292524",
        sidebar_border="#292524",
        sidebar_card_bg="#292524",
        sidebar_card_border="#44403C",
        sidebar_text="#E7E5E4",
        sidebar_brand="#FAFAF9",
        sidebar_muted="#A8A29E",
        accent="#D97706",
        accent_hover="#B45309",
        accent_soft="#FEF3C7",
        accent_soft_text="#92400E",
        accent_soft_border="#FCD34D",
        success="#059669",
        success_hover="#047857",
        success_text="#047857",
        warning="#B45309",
        warning_bg="#FFFBEB",
        warning_border="#FCD34D",
        warning_hover="#FEF3C7",
        danger="#DC2626",
        danger_bg="#FEF2F2",
        danger_border="#FCA5A5",
        danger_hover="#FEE2E2",
        danger_heading="#991B1B",
        danger_detail="#7F1D1D",
        danger_solid="#DC2626",
        danger_solid_hover="#B91C1C",
    ),
    "graphite_crimson": ThemeSpec(
        theme_id="graphite_crimson",
        name="Graphite Crimson",
        description="High-contrast dark graphite panels with crimson performance highlights",
        is_dark=True,
        app_bg="#121215",
        card_bg="#1B1B20",
        elevated_bg="#24242B",
        subtle_bg="#202026",
        input_bg="#16161A",
        disabled_bg="#27272E",
        border="#2D2D35",
        input_border="#3F3F48",
        divider="#27272E",
        text_primary="#F4F4F5",
        text_secondary="#D4D4D8",
        text_muted="#A1A1AA",
        sidebar_bg="#09090B",
        sidebar_hover="#18181B",
        sidebar_border="#27272A",
        sidebar_card_bg="#18181B",
        sidebar_card_border="#27272A",
        sidebar_text="#D4D4D8",
        sidebar_brand="#FAFAFA",
        sidebar_muted="#A1A1AA",
        accent="#E11D48",
        accent_hover="#BE123C",
        accent_soft="#3F1521",
        accent_soft_text="#FECDD3",
        accent_soft_border="#F43F5E",
        success="#10B981",
        success_hover="#059669",
        success_text="#34D399",
        warning="#FBBF24",
        warning_bg="#332509",
        warning_border="#92400E",
        warning_hover="#45320C",
        danger="#F87171",
        danger_bg="#3B1219",
        danger_border="#7F1D1D",
        danger_hover="#4C1620",
        danger_heading="#FCA5A5",
        danger_detail="#FECACA",
        danger_solid="#DC2626",
        danger_solid_hover="#B91C1C",
    ),
}

_ACTIVE_THEME_ID: str = DEFAULT_THEME_ID


def get_theme(theme_id: str | None = None) -> ThemeSpec:
    """Resolve a theme identifier safely, falling back to Workshop Light."""
    key = (theme_id or "").strip()
    return THEMES.get(key, THEMES[DEFAULT_THEME_ID])


def get_active_theme() -> ThemeSpec:
    """Return the currently active application theme."""
    return get_theme(_ACTIVE_THEME_ID)


def build_palette(theme: ThemeSpec) -> QPalette:
    """Build a matching Qt QPalette so native popups/dialogs follow Light/Dark mode."""
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor(theme.app_bg))
    pal.setColor(QPalette.ColorRole.WindowText, QColor(theme.text_primary))
    pal.setColor(QPalette.ColorRole.Base, QColor(theme.input_bg))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor(theme.subtle_bg))
    pal.setColor(QPalette.ColorRole.ToolTipBase, QColor(theme.elevated_bg))
    pal.setColor(QPalette.ColorRole.ToolTipText, QColor(theme.text_primary))
    pal.setColor(QPalette.ColorRole.Text, QColor(theme.text_primary))
    pal.setColor(QPalette.ColorRole.Button, QColor(theme.elevated_bg))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor(theme.text_secondary))
    pal.setColor(QPalette.ColorRole.Highlight, QColor(theme.accent))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#FFFFFF"))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(theme.text_muted))
    return pal


def build_stylesheet(theme_id: str = DEFAULT_THEME_ID) -> str:
    """Generate the complete application Qt stylesheet for the given theme."""
    t = get_theme(theme_id)
    chk_border = "#94A3B8" if t.is_dark else "#4B5563"
    dis_chk_bg = "#334155" if t.is_dark else "#93C5FD"
    scroll_handle = "#475569" if t.is_dark else "#CBD5E1"
    scroll_hover = "#64748B" if t.is_dark else "#94A3B8"
    return f"""
QMainWindow, QWidget {{
    background-color: {t.app_bg};
    color: {t.text_primary};
    font-family: "Segoe UI", sans-serif;
    font-size: 10pt;
}}

QDialog, QMessageBox {{
    background-color: {t.card_bg};
    color: {t.text_primary};
}}

QMenu {{
    background-color: {t.elevated_bg};
    color: {t.text_primary};
    border: 1px solid {t.border};
    border-radius: 6px;
    padding: 4px;
}}
QMenu::item {{
    padding: 6px 14px;
    border-radius: 4px;
}}
QMenu::item:selected {{
    background-color: {t.accent};
    color: #FFFFFF;
}}
QMenu::separator {{
    height: 1px;
    background: {t.divider};
    margin: 4px 6px;
}}

QToolTip {{
    background-color: {t.elevated_bg};
    color: {t.text_primary};
    border: 1px solid {t.border};
    border-radius: 6px;
    padding: 4px 8px;
}}

/* Sidebar */
QFrame#Sidebar {{
    background-color: {t.sidebar_bg};
    border-right: 1px solid {t.sidebar_border};
}}
QLabel#BrandTitle {{
    color: {t.sidebar_brand};
    font-size: 13.5px;
    font-weight: 700;
    background: transparent;
}}
QLabel#BrandSub {{
    color: {t.sidebar_muted};
    font-size: 11px;
    background: transparent;
}}
QPushButton#NavButton {{
    background: transparent;
    color: {t.sidebar_text};
    border: none;
    border-radius: 8px;
    text-align: left;
    padding: 9px 14px;
    font-size: 13px;
    font-weight: 500;
    min-height: 22px;
}}
QPushButton#NavButton:hover {{
    background-color: {t.sidebar_hover};
    color: #FFFFFF;
}}
QPushButton#NavButton:checked {{
    background-color: {t.accent};
    color: #FFFFFF;
    font-weight: 600;
}}
QFrame#ScannerStatusCard {{
    background-color: {t.sidebar_card_bg};
    border: 1px solid {t.sidebar_card_border};
    border-radius: 10px;
    padding: 10px;
}}

/* Header bar */
QFrame#TopBar {{
    background-color: {t.elevated_bg};
    border-bottom: 1px solid {t.border};
}}
QLabel#PageTitle {{
    color: {t.text_primary};
    font-size: 17px;
    font-weight: 700;
    background: transparent;
}}
QLabel#PageSub {{
    color: {t.text_muted};
    font-size: 11.5px;
    background: transparent;
}}

/* Elevated clean cards */
QFrame#SectionCard {{
    background-color: {t.card_bg};
    border: 1px solid {t.border};
    border-radius: 10px;
}}
QFrame#StatTile {{
    background-color: {t.card_bg};
    border: 1px solid {t.border};
    border-radius: 10px;
}}

/* Theme picker cards */
QFrame[themeCard="true"] {{
    background-color: {t.subtle_bg};
    border: 1.5px solid {t.border};
    border-radius: 10px;
}}
QFrame[themeCard="true"]:hover {{
    border-color: {t.accent_soft_border};
    background-color: {t.accent_soft};
}}
QFrame[themeCard="true"][selected="true"] {{
    border: 2px solid {t.accent};
    background-color: {t.accent_soft};
}}

/* Semantic text & frame roles */
QLabel[textRole="title"] {{
    color: {t.text_primary};
    font-size: 14px;
    font-weight: 700;
}}
QLabel[textRole="heading"] {{
    color: {t.text_primary};
    font-weight: 700;
}}
QLabel[textRole="secondary"] {{
    color: {t.text_secondary};
}}
QLabel[textRole="muted"] {{
    color: {t.text_muted};
}}
QLabel[textRole="accent"] {{
    color: {t.accent};
    font-weight: 700;
}}
QLabel[textRole="success"] {{
    color: {t.success_text};
    font-weight: 600;
}}
QLabel[textRole="warning"] {{
    color: {t.warning};
    font-weight: 600;
}}
QLabel[textRole="danger"] {{
    color: {t.danger};
    font-weight: 600;
}}
QFrame[frameRole="divider"] {{
    background-color: {t.divider};
    max-height: 1px;
    border: none;
}}
QLabel[frameRole="infoBox"] {{
    background-color: {t.subtle_bg};
    border: 1px solid {t.border};
    border-radius: 8px;
    padding: 10px;
    color: {t.text_secondary};
}}
QFrame#UpdateBanner {{
    background-color: {t.accent_soft};
    border: 1px solid {t.accent_soft_border};
    border-radius: 10px;
    padding: 6px 12px;
}}
QLabel#UpdateBannerLabel {{
    color: {t.accent_soft_text};
    font-weight: 600;
    font-size: 12.5px;
}}

/* Inputs */
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{
    background-color: {t.input_bg};
    color: {t.text_primary};
    border: 1px solid {t.input_border};
    border-radius: 7px;
    min-height: 30px;
    padding: 2px 10px;
}}
QLineEdit:hover, QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover {{
    border-color: {t.text_muted};
}}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QTextEdit:focus {{
    border: 1.5px solid {t.accent};
}}
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled {{
    background-color: {t.disabled_bg};
    color: {t.text_muted};
}}
QComboBox QAbstractItemView {{
    background-color: {t.elevated_bg};
    color: {t.text_primary};
    border: 1px solid {t.border};
    selection-background-color: {t.accent_soft};
    selection-color: {t.accent_soft_text};
}}
QTextEdit {{
    background-color: {t.input_bg};
    color: {t.text_primary};
    border: 1px solid {t.input_border};
    border-radius: 7px;
    padding: 6px 10px;
}}
QComboBox::drop-down {{
    border: none;
    width: 24px;
}}

/* Buttons */
QPushButton {{
    background-color: {t.elevated_bg};
    color: {t.text_secondary};
    border: 1px solid {t.input_border};
    border-radius: 7px;
    min-height: 30px;
    padding: 4px 14px;
    font-weight: 500;
}}
QPushButton:hover {{
    background-color: {t.subtle_bg};
    border-color: {t.text_muted};
}}
QPushButton:pressed {{
    background-color: {t.disabled_bg};
}}
QPushButton:disabled {{
    color: {t.text_muted};
    background-color: {t.disabled_bg};
    border-color: {t.border};
}}
QPushButton[variant="primary"] {{
    background-color: {t.accent};
    color: #FFFFFF;
    border: 1px solid {t.accent};
    font-weight: 600;
}}
QPushButton[variant="primary"]:hover {{
    background-color: {t.accent_hover};
    border-color: {t.accent_hover};
}}
QPushButton[variant="success"] {{
    background-color: {t.success};
    color: #FFFFFF;
    border: 1px solid {t.success};
    font-weight: 600;
}}
QPushButton[variant="success"]:hover {{
    background-color: {t.success_hover};
    border-color: {t.success_hover};
}}
QPushButton[variant="warning"] {{
    background-color: {t.warning_bg};
    color: {t.warning};
    border: 1px solid {t.warning_border};
    font-weight: 600;
}}
QPushButton[variant="warning"]:hover {{
    background-color: {t.warning_hover};
}}
QPushButton[variant="danger"] {{
    background-color: {t.danger_bg};
    color: {t.danger};
    border: 1px solid {t.danger_border};
    font-weight: 600;
}}
QPushButton[variant="danger"]:hover {{
    background-color: {t.danger_hover};
    border-color: {t.danger};
}}
QPushButton[variant="danger-solid"] {{
    background-color: {t.danger_solid};
    color: #FFFFFF;
    border: 1px solid {t.danger_solid};
    font-weight: 600;
}}
QPushButton[variant="danger-solid"]:hover {{
    background-color: {t.danger_solid_hover};
}}

/* Tables */
QTableWidget {{
    background-color: {t.card_bg};
    alternate-background-color: {t.subtle_bg};
    color: {t.text_primary};
    border: 1px solid {t.border};
    border-radius: 8px;
    gridline-color: {t.divider};
    selection-background-color: {t.accent_soft};
    selection-color: {t.accent_soft_text};
    outline: none;
}}
QTableWidget::item {{
    padding: 4px 8px;
}}
QHeaderView::section {{
    background-color: {t.subtle_bg};
    color: {t.text_muted};
    font-weight: 600;
    font-size: 11.5px;
    padding: 8px 10px;
    border: none;
    border-bottom: 1px solid {t.border};
}}
QTableCornerButton::section {{
    background-color: {t.subtle_bg};
    border: none;
    border-bottom: 1px solid {t.border};
}}

/* Checkboxes & Radio buttons */
QCheckBox, QRadioButton {{
    background: transparent;
    spacing: 8px;
    color: {t.text_secondary};
}}
QCheckBox:disabled, QRadioButton:disabled {{
    color: {t.text_muted};
}}
QCheckBox::indicator, QTableWidget::indicator, QAbstractItemView::indicator {{
    width: 16px;
    height: 16px;
    border: 2px solid {chk_border};
    border-radius: 4px;
    background-color: {t.input_bg};
}}
QCheckBox::indicator:hover, QTableWidget::indicator:hover, QAbstractItemView::indicator:hover {{
    border-color: {t.accent};
    background-color: {t.accent_soft};
}}
QCheckBox::indicator:checked, QTableWidget::indicator:checked, QAbstractItemView::indicator:checked {{
    background-color: {t.accent};
    border: 2px solid {t.accent_hover};
    image: url(ui:checkbox_check.png);
}}
QCheckBox::indicator:checked:hover, QTableWidget::indicator:checked:hover, QAbstractItemView::indicator:checked:hover {{
    background-color: {t.accent_hover};
    border-color: {t.accent_soft_border};
}}
QCheckBox::indicator:disabled, QTableWidget::indicator:disabled, QAbstractItemView::indicator:disabled {{
    border-color: {t.input_border};
    background-color: {t.disabled_bg};
}}
QCheckBox::indicator:checked:disabled, QTableWidget::indicator:checked:disabled, QAbstractItemView::indicator:checked:disabled {{
    background-color: {dis_chk_bg};
    border-color: {dis_chk_bg};
    image: url(ui:checkbox_check.png);
}}
QRadioButton::indicator {{
    width: 16px;
    height: 16px;
    border: 2px solid {chk_border};
    border-radius: 10px;
    background-color: {t.input_bg};
}}
QRadioButton::indicator:hover {{
    border-color: {t.accent};
    background-color: {t.accent_soft};
}}
QRadioButton::indicator:checked {{
    background-color: {t.accent};
    border: 2px solid {t.accent_hover};
    image: url(ui:radio_dot.png);
}}
QRadioButton::indicator:checked:hover {{
    background-color: {t.accent_hover};
    border-color: {t.accent_soft_border};
}}
QRadioButton::indicator:disabled {{
    border-color: {t.input_border};
    background-color: {t.disabled_bg};
}}

/* Scrollbars & misc */
QScrollBar:vertical {{
    background: transparent;
    width: 10px;
    margin: 2px;
}}
QScrollBar::handle:vertical {{
    background: {scroll_handle};
    border-radius: 5px;
    min-height: 24px;
}}
QScrollBar::handle:vertical:hover {{
    background: {scroll_hover};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: transparent;
    height: 0px;
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 10px;
    margin: 2px;
}}
QScrollBar::handle:horizontal {{
    background: {scroll_handle};
    border-radius: 5px;
    min-width: 24px;
}}
QScrollBar::handle:horizontal:hover {{
    background: {scroll_hover};
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
    background: transparent;
    width: 0px;
}}
QProgressBar {{
    background-color: {t.subtle_bg};
    color: {t.text_primary};
    border: 1px solid {t.border};
    border-radius: 6px;
    text-align: center;
}}
QProgressBar::chunk {{
    background-color: {t.accent};
    border-radius: 5px;
}}
QSplitter::handle {{
    background-color: transparent;
}}
QLabel {{
    background: transparent;
}}
QScrollArea {{
    background: transparent;
    border: none;
}}
QStatusBar {{
    background-color: {t.elevated_bg};
    border-top: 1px solid {t.border};
    color: {t.text_muted};
    font-size: 11.5px;
}}
"""


def _set_windows_dark_titlebar(window: QWidget, enabled: bool) -> None:
    """Apply dark or light native window frame attribute on Windows 10/11 when available."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        hwnd = int(window.winId())
        value = ctypes.c_int(1 if enabled else 0)
        dwm = ctypes.windll.dwmapi
        for attr in (20, 19):
            dwm.DwmSetWindowAttribute(
                hwnd, attr, ctypes.byref(value), ctypes.sizeof(value)
            )
    except Exception:
        pass


def apply_app_theme(theme_id: str | None, window: QWidget | None = None) -> ThemeSpec:
    """Apply the selected theme stylesheet and palette live across the application."""
    global _ACTIVE_THEME_ID
    theme = get_theme(theme_id)
    _ACTIVE_THEME_ID = theme.theme_id
    app = QApplication.instance()
    if app is not None:
        app.setPalette(build_palette(theme))
        app.setStyleSheet(build_stylesheet(theme.theme_id))
    if window is not None:
        _set_windows_dark_titlebar(window, theme.is_dark)
    return theme


APP_STYLESHEET = build_stylesheet(DEFAULT_THEME_ID)
