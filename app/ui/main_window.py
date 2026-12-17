"""Redesigned Main Window with modern sidebar navigation and unified barcode routing."""

from __future__ import annotations

import os

from PySide6.QtCore import QSize, QTimer, Qt
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QStatusBar,
    QVBoxLayout,
    QWidget,
)

from app.barcode_service import (
    CameraScannerWorker,
    GlobalWedgeFilter,
    SerialScannerWorker,
    normalize_scanned_barcode,
    play_scan_beep,
)
from app.config import APP_NAME, APP_SUBTITLE, APP_VERSION
from app.database import DatabaseManager
from app.ui.billing_tab import BillingTab
from app.ui.dashboard_tab import DashboardTab
from app.ui.inventory_tab import InventoryTab
from app.ui.part_dialog import PartDialog
from app.ui.print_tab import PrintTab
from app.ui.scan_tab import ScanTab
from app.ui.settings_tab import SettingsTab
from app.ui.sync_tab import SyncTab
from app.ui.theme import (
    NAV_ICONS,
    ThemeSpec,
    apply_app_theme,
    get_active_theme,
    get_brand_icon,
    get_brand_pixmap,
    make_svg_icon,
)
from app.ui.updates_tab import UpdatesTab
from app.updater import finalize_pending_update_history, launch_restart


class MainWindow(QMainWindow):
    """Primary desktop window with sidebar navigation, scanner hub, and store pages."""

    def __init__(self, db: DatabaseManager) -> None:
        super().__init__()
        self.db = db
        self.serial_worker: SerialScannerWorker | None = None
        self.camera_worker: CameraScannerWorker | None = None

        self.setWindowTitle(f"{APP_NAME} — {APP_SUBTITLE}")
        self.setWindowIcon(get_brand_icon())
        self.resize(1380, 860)
        self.setMinimumSize(1100, 700)

        self._nav_buttons: list[tuple[QPushButton, str, str, str]] = []
        self._nav_icon_cache: dict[tuple, object] = {}
        self._pending_update_manifest = None
        finalize_pending_update_history(self.db)
        initial_theme = self.db.get_setting("app_theme", "classic_blue")
        apply_app_theme(initial_theme, self)
        self._build_ui()
        self._setup_global_wedge()
        self._apply_settings()
        self._refresh_theme_widgets(get_active_theme())
        self._maybe_autoconnect_serial()
        if os.environ.get("QT_QPA_PLATFORM") != "offscreen":
            QTimer.singleShot(2000, self.updates_tab.start_background_update_check)
            QTimer.singleShot(450, self.sync_tab.start_background_sync)

    def _build_ui(self) -> None:
        root = QWidget()
        root_layout = QHBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # ---- Left Sidebar ----
        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(248)
        side_layout = QVBoxLayout(sidebar)
        side_layout.setContentsMargins(14, 18, 14, 16)
        side_layout.setSpacing(6)

        brand_row = QHBoxLayout()
        brand_row.setSpacing(10)
        logo_lbl = QLabel()
        logo_lbl.setPixmap(get_brand_pixmap(38))
        logo_lbl.setFixedSize(38, 38)

        brand_text_col = QVBoxLayout()
        brand_text_col.setSpacing(1)
        self.store_title_lbl = QLabel(self.db.get_setting("store_name", APP_NAME))
        self.store_title_lbl.setObjectName("BrandTitle")
        self.store_title_lbl.setWordWrap(True)
        sub_lbl = QLabel("Inventory && Barcode POS")
        sub_lbl.setObjectName("BrandSub")
        brand_text_col.addWidget(self.store_title_lbl)
        brand_text_col.addWidget(sub_lbl)

        brand_row.addWidget(logo_lbl)
        brand_row.addLayout(brand_text_col, 1)
        side_layout.addLayout(brand_row)
        side_layout.addSpacing(14)

        self.sidebar_sep = QFrame()
        self.sidebar_sep.setFrameShape(QFrame.Shape.HLine)
        side_layout.addWidget(self.sidebar_sep)
        side_layout.addSpacing(8)

        # Pages
        self.stack = QStackedWidget()
        self.dashboard_tab = DashboardTab(self.db)
        self.inventory_tab = InventoryTab(self.db)
        self.scan_tab = ScanTab(self.db)
        self.billing_tab = BillingTab(self.db)
        self.settings_tab = SettingsTab(self.db)
        self.print_tab = PrintTab(self.db, known_printers=self.settings_tab.known_printers)
        self.sync_tab = SyncTab(self.db)
        self.updates_tab = UpdatesTab(self.db)

        nav_specs = [
            ("Dashboard", "Overview, low stock & daily profit", "dashboard", self.dashboard_tab),
            ("Parts Catalog", "Manage spare parts, racks & stock levels", "inventory", self.inventory_tab),
            ("Barcode Scanner", "USB Wedge, Serial COM & Camera scan", "scan", self.scan_tab),
            ("Billing && POS", "Scan to cart, receipts & recent invoices", "billing", self.billing_tab),
            ("Print Center", "Per-PC printer setup, A5-on-A4 layout & reprints", "printer", self.print_tab),
            ("Cloud Sync", "Sync added parts, stock & sales across PCs", "sync", self.sync_tab),
            ("Updates", "Online & USB offline updates", "updates", self.updates_tab),
            ("Settings", "Store info, scanner defaults & security", "settings", self.settings_tab),
        ]

        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)

        for idx, (label, subtitle, icon_key, page) in enumerate(nav_specs):
            self.stack.addWidget(page)
            btn = QPushButton(label)
            btn.setObjectName("NavButton")
            btn.setCheckable(True)
            btn.setIconSize(QSize(18, 18))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._nav_group.addButton(btn, idx)
            self._nav_buttons.append((btn, icon_key, label.replace("&&", "&"), subtitle))
            side_layout.addWidget(btn)

        self._nav_group.idClicked.connect(self._switch_page)
        side_layout.addStretch()

        # Sidebar bottom scanner status card
        status_card = QFrame()
        status_card.setObjectName("ScannerStatusCard")
        sc_layout = QVBoxLayout(status_card)
        sc_layout.setContentsMargins(6, 4, 6, 4)
        sc_layout.setSpacing(4)
        self.sc_title = QLabel("SCANNER STATUS")
        sc_layout.addWidget(self.sc_title)
        self.sidebar_wedge_lbl = QLabel("• USB Wedge: Ready")
        self.sidebar_serial_lbl = QLabel("• Serial COM: Off")
        self.sidebar_cam_lbl = QLabel("• Camera: Off")
        sc_layout.addWidget(self.sidebar_wedge_lbl)
        sc_layout.addWidget(self.sidebar_serial_lbl)
        sc_layout.addWidget(self.sidebar_cam_lbl)
        side_layout.addWidget(status_card)

        self.ver_lbl = QLabel(f"v{APP_VERSION}  •  SS Auto Spare Parts")
        self.ver_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        side_layout.addWidget(self.ver_lbl)

        root_layout.addWidget(sidebar)

        # ---- Right Main Area ----
        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)

        # Clean Top Bar
        topbar = QFrame()
        topbar.setObjectName("TopBar")
        topbar.setFixedHeight(60)
        tb_layout = QHBoxLayout(topbar)
        tb_layout.setContentsMargins(22, 8, 22, 8)
        tb_layout.setSpacing(12)

        title_col = QVBoxLayout()
        title_col.setSpacing(1)
        self.page_title_lbl = QLabel("Dashboard")
        self.page_title_lbl.setObjectName("PageTitle")
        self.page_sub_lbl = QLabel("Overview, low stock & daily profit")
        self.page_sub_lbl.setObjectName("PageSub")
        title_col.addWidget(self.page_title_lbl)
        title_col.addWidget(self.page_sub_lbl)

        self.top_sync_btn = QPushButton("Sync")
        self.top_sync_btn.setToolTip("Sync spare parts, stock & sales via Private GitHub Gist")
        self.top_sync_btn.clicked.connect(self._on_top_sync_clicked)
        quick_scan_btn = QPushButton("Quick Scan")
        quick_scan_btn.clicked.connect(lambda: self._switch_page(2))
        quick_bill_btn = QPushButton("New Bill")
        quick_bill_btn.setProperty("variant", "primary")
        quick_bill_btn.clicked.connect(lambda: self._switch_page(3))

        tb_layout.addLayout(title_col, 1)
        tb_layout.addWidget(self.top_sync_btn)
        tb_layout.addWidget(quick_scan_btn)
        tb_layout.addWidget(quick_bill_btn)
        right_layout.addWidget(topbar)

        # Padded content host
        content_host = QWidget()
        content_layout = QVBoxLayout(content_host)
        content_layout.setContentsMargins(20, 18, 20, 16)
        content_layout.setSpacing(12)

        # Non-intrusive GitHub Update Notification Banner
        self.update_banner = QFrame()
        self.update_banner.setObjectName("UpdateBanner")
        self.update_banner.setVisible(False)
        ub_layout = QHBoxLayout(self.update_banner)
        ub_layout.setContentsMargins(6, 4, 6, 4)
        ub_layout.setSpacing(10)
        self.update_banner_lbl = QLabel("A new update is available on GitHub.")
        self.update_banner_lbl.setObjectName("UpdateBannerLabel")
        ub_install_btn = QPushButton("Update Now && Restart")
        ub_install_btn.setProperty("variant", "primary")
        ub_install_btn.clicked.connect(self._on_banner_install_clicked)
        ub_view_btn = QPushButton("Details")
        ub_view_btn.clicked.connect(lambda: self._switch_page(self.stack.indexOf(self.updates_tab)))
        ub_skip_btn = QPushButton("Skip Version")
        ub_skip_btn.clicked.connect(self._on_banner_skip_clicked)
        ub_close_btn = QPushButton("Later")
        ub_close_btn.clicked.connect(self.update_banner.hide)
        ub_layout.addWidget(self.update_banner_lbl, 1)
        ub_layout.addWidget(ub_view_btn)
        ub_layout.addWidget(ub_skip_btn)
        ub_layout.addWidget(ub_close_btn)
        ub_layout.addWidget(ub_install_btn)
        content_layout.addWidget(self.update_banner)

        content_layout.addWidget(self.stack, 1)
        right_layout.addWidget(content_host, 1)

        root_layout.addWidget(right_panel, 1)
        self.setCentralWidget(root)

        status = QStatusBar()
        self.setStatusBar(status)
        status.showMessage("Ready — Scan a barcode anytime using USB wedge, Serial COM port, or Webcam.")

        # Cross-page signals
        self.inventory_tab.inventory_changed.connect(self._on_inventory_changed)
        self.inventory_tab.new_badges_updated.connect(self._refresh_nav_badges)
        self.inventory_tab.send_parts_to_bill_requested.connect(self._send_parts_to_bill)
        self.scan_tab.inventory_changed.connect(self._on_inventory_changed)
        self.billing_tab.inventory_changed.connect(self._on_inventory_changed)
        self.billing_tab.print_preferences_saved.connect(self._on_print_preferences_saved)
        self.print_tab.print_settings_saved.connect(self._on_print_preferences_saved)
        self.scan_tab.send_to_bill_requested.connect(self._send_barcode_to_bill)
        self.scan_tab.send_part_to_bill_requested.connect(self._send_part_id_to_bill)
        self.settings_tab.settings_saved.connect(self._on_settings_saved)
        self.settings_tab.password_updated.connect(self.sync_tab.schedule_debounced_push)
        self.settings_tab.theme_changed.connect(self._on_theme_changed)
        self.dashboard_tab.password_configured.connect(self.settings_tab.refresh_password_status)
        self.dashboard_tab.password_configured.connect(self.sync_tab.schedule_debounced_push)
        self.dashboard_tab.profit_reset_completed.connect(self.sync_tab.schedule_debounced_push)
        self.updates_tab.restart_requested.connect(self._restart_application)
        self.updates_tab.update_available.connect(self._on_update_available)
        self.updates_tab.update_applied.connect(self._on_update_applied)
        self.updates_tab.settings_changed.connect(self.sync_tab.schedule_debounced_push)
        self.sync_tab.sync_data_changed.connect(self._on_cloud_sync_data_changed)
        self.sync_tab.sync_status_updated.connect(self._on_sync_status_updated)
        self.sync_tab.busy_changed.connect(lambda busy: self.top_sync_btn.setEnabled(not busy))

        # Hardware scanner signals
        self.scan_tab.serial_connect_requested.connect(self.start_serial_scanner)
        self.scan_tab.serial_disconnect_requested.connect(self.stop_serial_scanner)
        self.scan_tab.camera_start_requested.connect(self.start_camera_scanner)
        self.scan_tab.camera_stop_requested.connect(self.stop_camera_scanner)

        self._switch_page(0)

    def _get_nav_icon(
        self,
        icon_key: str,
        color: str,
        badge_dot: bool = False,
        dot_color: str = "#3B82F6",
        dot_border: str = "#111827",
    ):
        key = (icon_key, color, badge_dot, dot_color, dot_border)
        icon = self._nav_icon_cache.get(key)
        if icon is None:
            icon = make_svg_icon(
                NAV_ICONS[icon_key],
                color,
                18,
                badge_dot=badge_dot,
                dot_color=dot_color,
                dot_border=dot_border,
            )
            self._nav_icon_cache[key] = icon
        return icon

    def _refresh_nav_badges(self) -> None:
        t = get_active_theme()
        new_count = self.db.count_new_parts()
        current_idx = self.stack.currentIndex()
        for idx, (btn, icon_key, title, subtitle) in enumerate(self._nav_buttons):
            active = idx == current_idx
            icon_color = "#FFFFFF" if active else t.sidebar_muted
            if icon_key == "inventory":
                has_new = new_count > 0
                btn.setIcon(
                    self._get_nav_icon(
                        icon_key,
                        icon_color,
                        badge_dot=has_new,
                        dot_color=t.accent,
                        dot_border=t.sidebar_bg,
                    )
                )
                btn.setText(f"{title} ({new_count})" if has_new else title)
                btn.setToolTip(
                    f"{new_count} new item(s) added — review in Parts Catalog"
                    if has_new
                    else subtitle
                )
            elif icon_key == "updates":
                has_update = self._pending_update_manifest is not None
                btn.setIcon(
                    self._get_nav_icon(
                        icon_key,
                        icon_color,
                        badge_dot=has_update,
                        dot_color=t.accent,
                        dot_border=t.sidebar_bg,
                    )
                )
                btn.setText("Updates (New)" if has_update else title)
                btn.setToolTip(
                    f"Update v{self._pending_update_manifest.version} available"
                    if has_update
                    else subtitle
                )
            else:
                btn.setIcon(self._get_nav_icon(icon_key, icon_color))

    def _switch_page(self, index: int) -> None:
        if not (0 <= index < self.stack.count()):
            return
        self.stack.setCurrentIndex(index)
        for idx, (btn, _icon_key, title, subtitle) in enumerate(self._nav_buttons):
            active = idx == index
            btn.setChecked(active)
            if active:
                self.page_title_lbl.setText(title)
                self.page_sub_lbl.setText(subtitle)
        self._refresh_nav_badges()

    @property
    def page_count(self) -> int:
        return self.stack.count()

    def _setup_global_wedge(self) -> None:
        self.wedge_filter = GlobalWedgeFilter(self)
        self.wedge_filter.barcode_detected.connect(
            lambda code: self._on_barcode_received(code, "wedge")
        )
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self.wedge_filter)

    def _apply_settings(self, sync_tax: bool = True) -> None:
        s = self.db.get_settings()
        self.store_title_lbl.setText(s.get("store_name", APP_NAME))
        self.wedge_filter.enabled = s.get("wedge_global_capture", "1") == "1"
        self.billing_tab.refresh_currency(s.get("currency_symbol", "₹"))
        if sync_tax:
            self.billing_tab.tax_spin.setValue(float(s.get("tax_percent", "18.0") or 0.0))
        self._refresh_scanner_pill()

    def _maybe_autoconnect_serial(self) -> None:
        s = self.db.get_settings()
        if s.get("serial_autoconnect", "0") == "1" and s.get("serial_port"):
            baud = int(s.get("serial_baudrate", "9600") or 9600)
            self.start_serial_scanner(s["serial_port"], baud)

    def _on_theme_changed(self, theme_id: str) -> None:
        theme = apply_app_theme(theme_id, self)
        self._refresh_theme_widgets(theme)

    def _refresh_theme_widgets(self, theme: ThemeSpec) -> None:
        self.sidebar_sep.setStyleSheet(
            f"background-color: {theme.sidebar_border}; max-height: 1px; border: none;"
        )
        self.sc_title.setStyleSheet(
            f"color: {theme.sidebar_muted}; font-size: 10px; font-weight: 700; letter-spacing: 0.8px;"
        )
        self.ver_lbl.setStyleSheet(
            f"color: {theme.sidebar_muted}; font-size: 11px; margin-top: 4px;"
        )
        self._refresh_scanner_pill()
        self._refresh_nav_badges()
        self.dashboard_tab.apply_theme(theme)
        self.inventory_tab.apply_theme(theme)
        self.billing_tab.apply_theme(theme)
        self.scan_tab.apply_theme(theme)
        self.print_tab.apply_theme(theme)
        self.settings_tab.apply_theme(theme)

    def _refresh_scanner_pill(self) -> None:
        t = get_active_theme()
        if self.wedge_filter.enabled:
            self.sidebar_wedge_lbl.setText("• USB Wedge: Ready")
            self.sidebar_wedge_lbl.setStyleSheet("color: #34D399; font-size: 11.5px; font-weight: 500;")
        else:
            self.sidebar_wedge_lbl.setText("• USB Wedge: Focused Only")
            self.sidebar_wedge_lbl.setStyleSheet("color: #FBBF24; font-size: 11.5px;")

        if self.serial_worker and self.serial_worker.isRunning():
            self.sidebar_serial_lbl.setText(f"• Serial: {self.serial_worker.port}")
            self.sidebar_serial_lbl.setStyleSheet("color: #34D399; font-size: 11.5px; font-weight: 500;")
        else:
            self.sidebar_serial_lbl.setText("• Serial COM: Off")
            self.sidebar_serial_lbl.setStyleSheet(f"color: {t.sidebar_muted}; font-size: 11.5px;")

        if self.camera_worker and self.camera_worker.isRunning():
            self.sidebar_cam_lbl.setText(f"• Camera: #{self.camera_worker.camera_index}")
            self.sidebar_cam_lbl.setStyleSheet("color: #34D399; font-size: 11.5px; font-weight: 500;")
        else:
            self.sidebar_cam_lbl.setText("• Camera: Off")
            self.sidebar_cam_lbl.setStyleSheet(f"color: {t.sidebar_muted}; font-size: 11.5px;")

    def _on_inventory_changed(self) -> None:
        self.dashboard_tab.refresh()
        self.inventory_tab.refresh()
        self.scan_tab.refresh_current_part()
        self.billing_tab.sync_cart_with_db()
        self.print_tab.refresh_invoices()
        self._refresh_nav_badges()
        self.sync_tab.refresh_local_summary()
        self.sync_tab.schedule_debounced_push()

    def _on_settings_saved(self) -> None:
        self._apply_settings(sync_tax=not bool(self.billing_tab.cart))
        self.dashboard_tab.refresh()
        self.inventory_tab.refresh()
        self._refresh_nav_badges()
        self.billing_tab._refresh_cart_table()
        self.billing_tab.refresh_invoices()
        self.settings_tab.load_settings(refresh_hardware=False)
        if not self.print_tab.has_unsaved_changes():
            self.print_tab.load_settings(refresh_hardware=False)
        self.print_tab.refresh_invoices()
        self.sync_tab.load_settings()
        self.updates_tab.load_settings()
        self.scan_tab.refresh_devices(refresh_ports=False)
        self.sync_tab.refresh_local_summary()
        self.sync_tab.schedule_debounced_push()

    def _on_print_preferences_saved(self) -> None:
        if not self.settings_tab.has_unsaved_changes():
            self.settings_tab.load_settings(refresh_hardware=False)
        if not self.print_tab.has_unsaved_changes():
            self.print_tab.load_settings(refresh_hardware=False)
        self.billing_tab.refresh_invoices()
        self.print_tab.refresh_invoices()
        self.sync_tab.schedule_debounced_push()

    def _on_top_sync_clicked(self) -> None:
        token = (
            self.sync_tab.token_edit.text().strip()
            or self.db.get_setting("sync_github_token", "").strip()
        )
        if not token:
            self._switch_page(self.stack.indexOf(self.sync_tab))
            return
        self.sync_tab.start_sync(silent=False)

    def _on_cloud_sync_data_changed(self) -> None:
        keep_bill_tax = bool(self.billing_tab.cart) or self.billing_tab.tax_spin.hasFocus()
        self._apply_settings(sync_tax=not keep_bill_tax)
        self.dashboard_tab.refresh()
        self.inventory_tab.refresh()
        self.scan_tab.refresh_current_part()
        self.billing_tab.sync_cart_with_db()
        self._refresh_nav_badges()
        self.billing_tab.refresh_invoices()
        self.print_tab.refresh_invoices()
        if not self.settings_tab.has_unsaved_changes():
            self.settings_tab.load_settings(refresh_hardware=False)
        if not self.print_tab.has_unsaved_changes():
            self.print_tab.load_settings(refresh_hardware=False)
        if not (self.updates_tab.url_edit.hasFocus() or self.updates_tab.token_edit.hasFocus()):
            self.updates_tab.load_settings()
        if not (self.serial_worker and self.serial_worker.isRunning()):
            self.scan_tab.baud_combo.setCurrentText(self.db.get_setting("serial_baudrate", "9600"))

    def _on_sync_status_updated(self, status_text: str) -> None:
        self.top_sync_btn.setToolTip(f"Cloud Sync: {status_text}")
        if status_text.startswith("Syncing"):
            self.top_sync_btn.setText("Syncing...")
        else:
            self.top_sync_btn.setText("Sync")
        self.statusBar().showMessage(f"Cloud Sync: {status_text}", 5000)

    def _send_barcode_to_bill(self, code: str) -> None:
        self._switch_page(3)
        self.billing_tab.add_barcode_to_cart(code, fallback_search=False)

    def _send_part_id_to_bill(self, part_id: int) -> None:
        self._switch_page(3)
        self.billing_tab.add_part_by_id(part_id)

    def _send_parts_to_bill(self, parts: list) -> None:
        self._switch_page(3)
        self.billing_tab.add_multiple_parts_to_cart(parts)

    # ---- Serial COM Scanner ----

    def start_serial_scanner(self, port: str, baudrate: int) -> None:
        self.stop_serial_scanner()
        self.serial_worker = SerialScannerWorker(port=port, baudrate=baudrate, parent=self)
        self.serial_worker.barcode_scanned.connect(self._on_barcode_received)
        self.serial_worker.status_changed.connect(self._on_serial_status)
        self.serial_worker.error_occurred.connect(
            lambda msg: QMessageBox.warning(self, "Serial Scanner", msg)
        )
        self.serial_worker.start()

    def stop_serial_scanner(self) -> None:
        if self.serial_worker is not None:
            worker = self.serial_worker
            self.serial_worker = None
            try:
                worker.barcode_scanned.disconnect(self._on_barcode_received)
                worker.status_changed.disconnect(self._on_serial_status)
            except (RuntimeError, TypeError):
                pass
            worker.stop()
            worker.wait(1500)
        self.scan_tab.set_serial_status(False, "Disconnected")
        self._refresh_scanner_pill()

    def _on_serial_status(self, connected: bool, message: str) -> None:
        sender = self.sender()
        if sender is not None and sender is not self.serial_worker:
            return
        self.scan_tab.set_serial_status(connected, message)
        self._refresh_scanner_pill()
        self.statusBar().showMessage(message, 4000)

    # ---- Camera Scanner ----

    def start_camera_scanner(self, camera_index: int) -> None:
        self.stop_camera_scanner()
        self.camera_worker = CameraScannerWorker(camera_index=camera_index, parent=self)
        self.camera_worker.frame_ready.connect(self.scan_tab.update_camera_frame)
        self.camera_worker.barcode_scanned.connect(self._on_barcode_received)
        self.camera_worker.status_changed.connect(self._on_camera_status)
        self.camera_worker.error_occurred.connect(
            lambda msg: QMessageBox.warning(self, "Camera Scanner", msg)
        )
        self.camera_worker.start()

    def stop_camera_scanner(self) -> None:
        if self.camera_worker is not None:
            worker = self.camera_worker
            self.camera_worker = None
            try:
                worker.frame_ready.disconnect(self.scan_tab.update_camera_frame)
                worker.barcode_scanned.disconnect(self._on_barcode_received)
                worker.status_changed.disconnect(self._on_camera_status)
            except (RuntimeError, TypeError):
                pass
            worker.stop()
            worker.wait(2000)
        self.scan_tab.set_camera_status(False, "Off")
        self._refresh_scanner_pill()

    def _on_camera_status(self, active: bool, message: str) -> None:
        sender = self.sender()
        if sender is not None and sender is not self.camera_worker:
            return
        self.scan_tab.set_camera_status(active, message)
        self._refresh_scanner_pill()
        self.statusBar().showMessage(message, 4000)

    # ---- Unified Barcode Routing ----

    def _on_barcode_received(self, code: str, source: str) -> None:
        cleaned = normalize_scanned_barcode(code)
        if not cleaned:
            return

        active_modal = QApplication.activeModalWidget()
        if active_modal is not None:
            if isinstance(active_modal, PartDialog):
                if self.db.get_setting("beep_on_scan", "1") == "1":
                    play_scan_beep()
                active_modal.set_scanned_barcode(cleaned)
                self.statusBar().showMessage(f"Scanned '{cleaned}' into Part dialog ({source})", 4000)
            return

        if self.db.get_setting("beep_on_scan", "1") == "1":
            play_scan_beep()

        current_page = self.stack.currentWidget()
        self.statusBar().showMessage(f"Scanned '{cleaned}' via {source}", 4000)

        if current_page is self.billing_tab:
            self.billing_tab.add_barcode_to_cart(cleaned, fallback_search=False)
        elif current_page is self.inventory_tab:
            self.inventory_tab.search_edit.setText(cleaned)
        else:
            self._switch_page(2)
            self.scan_tab.handle_barcode(cleaned, source=source)

    def _on_update_available(self, manifest) -> None:
        self._pending_update_manifest = manifest
        self.update_banner_lbl.setText(
            f"Update v{manifest.version} is available on GitHub (you are on v{APP_VERSION})."
        )
        self.update_banner.setVisible(True)
        self._refresh_nav_badges()

    def _on_update_applied(self) -> None:
        self._pending_update_manifest = None
        self.update_banner.hide()
        self._refresh_nav_badges()

    def _on_banner_install_clicked(self) -> None:
        if self._pending_update_manifest is None:
            return
        self.update_banner.hide()
        self._switch_page(self.stack.indexOf(self.updates_tab))
        self.updates_tab.install_pending_manifest_and_restart(self._pending_update_manifest)

    def _on_banner_skip_clicked(self) -> None:
        if self._pending_update_manifest is not None:
            self.db.update_settings(
                {"skipped_update_version": self._pending_update_manifest.version}
            )
            self.sync_tab.schedule_debounced_push()
        self._pending_update_manifest = None
        self.update_banner.hide()
        self._refresh_nav_badges()

    def _restart_application(self, swap_script_path: str) -> None:
        self.stop_serial_scanner()
        self.stop_camera_scanner()
        self.updates_tab.shutdown()
        self.sync_tab.shutdown()
        launch_restart(swap_script_path)
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def closeEvent(self, event: QCloseEvent) -> None:
        self.stop_serial_scanner()
        self.stop_camera_scanner()
        self.updates_tab.shutdown()
        self.sync_tab.shutdown()
        self.print_tab._clear_preview()
        self._nav_icon_cache.clear()
        super().closeEvent(event)
