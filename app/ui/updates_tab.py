"""Redesigned Updates page supporting automatic GitHub updates and USB offline packages."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.config import APP_VERSION, DATA_DIR, get_app_root
from app.database import DatabaseManager
from app.ui.widgets import SectionCard
from app.updater import (
    UpdateManifest,
    UpdateResult,
    apply_update_from_source,
    build_usb_update_package,
    check_online_update,
    download_update_file,
    inspect_update_folder,
    inspect_update_zip,
    is_newer_version,
)


class _CheckOnlineWorker(QThread):
    finished_manifest = Signal(object)
    failed = Signal(str)

    def __init__(self, url: str, token: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.url = url
        self.token = token

    def run(self) -> None:
        try:
            manifest = check_online_update(self.url, token=self.token)
            self.finished_manifest.emit(manifest)
        except Exception as exc:
            self.failed.emit(str(exc))


class _DownloadInstallWorker(QThread):
    progress = Signal(int, int)
    completed = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        manifest: UpdateManifest,
        db: DatabaseManager,
        token: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.manifest = manifest
        self.db = db
        self.token = token

    def run(self) -> None:
        try:
            with tempfile.TemporaryDirectory() as tmp:
                zip_path = Path(tmp) / "online_update.zip"
                download_update_file(
                    self.manifest.download_url,
                    zip_path,
                    expected_sha256=self.manifest.sha256,
                    progress_cb=lambda done, total: self.progress.emit(done, total),
                    token=self.token,
                )
                result = apply_update_from_source(
                    zip_path,
                    self.db,
                    source_type="online",
                )
                self.completed.emit(result)
        except Exception as exc:
            self.failed.emit(str(exc))


class UpdatesTab(QWidget):
    """Manage application updates over GitHub/Internet or USB drive."""

    restart_requested = Signal(str)
    update_available = Signal(object)
    update_applied = Signal()
    settings_changed = Signal()

    def __init__(self, db: DatabaseManager, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.db = db
        self._available_manifest: UpdateManifest | None = None
        self._last_result: UpdateResult | None = None
        self._check_worker: _CheckOnlineWorker | None = None
        self._install_worker: _DownloadInstallWorker | None = None
        self._silent_check = False
        self._auto_restart_after_install = False
        self._build_ui()
        self.refresh_history()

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

        # Installed App Info
        info_card = SectionCard(
            "Installed Application",
            "Store database and backups are always preserved across updates",
        )
        self.restart_btn = QPushButton("Restart App Now")
        self.restart_btn.setProperty("variant", "success")
        self.restart_btn.setEnabled(False)
        self.restart_btn.clicked.connect(self._on_restart_clicked)
        info_card.add_header_widget(self.restart_btn)

        info_form = QFormLayout()
        info_form.setVerticalSpacing(8)
        info_form.setHorizontalSpacing(14)
        mode_str = "Standalone Windows App" if getattr(sys, "frozen", False) else "Python Source Mode"
        self.version_lbl = QLabel(f"v{APP_VERSION} ({mode_str})")
        self.version_lbl.setProperty("textRole", "accent")
        self.install_dir_lbl = QLabel(str(get_app_root()))
        self.data_dir_lbl = QLabel(str(DATA_DIR))
        self.pending_restart_lbl = QLabel("Up to date — no pending restart.")
        self.pending_restart_lbl.setProperty("textRole", "muted")

        info_form.addRow("Current Version:", self.version_lbl)
        info_form.addRow("App Folder:", self.install_dir_lbl)
        info_form.addRow("Protected Data:", self.data_dir_lbl)
        info_form.addRow("Update Status:", self.pending_restart_lbl)
        info_card.body_layout.addLayout(info_form)
        layout.addWidget(info_card)

        # GitHub / Internet Update
        net_card = SectionCard(
            "GitHub / Internet Auto-Update",
            "Checks GitHub Releases automatically when opened, or check manually below",
        )

        self.auto_check_cb = QCheckBox("Automatically check GitHub for updates when the app opens")
        self.auto_check_cb.setChecked(self.db.get_setting("auto_check_updates", "1") == "1")
        self.auto_check_cb.toggled.connect(self._on_auto_check_toggled)
        net_card.body_layout.addWidget(self.auto_check_cb)

        url_row = QHBoxLayout()
        url_row.setSpacing(8)
        self.url_edit = QLineEdit(self.db.get_setting("update_manifest_url", ""))
        self.url_edit.setPlaceholderText(
            "https://api.github.com/repos/Justtaswinnn/ss-auto-spare-parts/releases/latest"
        )
        save_url_btn = QPushButton("Save Settings")
        save_url_btn.clicked.connect(self._save_online_settings)
        self.check_online_btn = QPushButton("Check GitHub / Online")
        self.check_online_btn.setProperty("variant", "primary")
        self.check_online_btn.clicked.connect(lambda: self._check_online(silent=False))
        url_row.addWidget(QLabel("Release URL:"))
        url_row.addWidget(self.url_edit, 1)
        url_row.addWidget(save_url_btn)
        url_row.addWidget(self.check_online_btn)
        net_card.body_layout.addLayout(url_row)

        token_row = QHBoxLayout()
        token_row.setSpacing(8)
        self.token_edit = QLineEdit(self.db.get_setting("github_token", ""))
        self.token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.token_edit.setPlaceholderText(
            "Optional GitHub Token (only needed if your GitHub repo is Private)"
        )
        token_row.addWidget(QLabel("Private Token:"))
        token_row.addWidget(self.token_edit, 1)
        net_card.body_layout.addLayout(token_row)

        self.online_status_lbl = QLabel("Ready to check GitHub Releases for updates.")
        self.online_status_lbl.setProperty("textRole", "muted")
        net_card.body_layout.addWidget(self.online_status_lbl)

        self.release_notes_view = QTextEdit()
        self.release_notes_view.setReadOnly(True)
        self.release_notes_view.setMaximumHeight(90)
        self.release_notes_view.setPlaceholderText("Release notes for available online updates will appear here...")
        net_card.body_layout.addWidget(self.release_notes_view)

        dl_row = QHBoxLayout()
        self.download_progress = QProgressBar()
        self.download_progress.setRange(0, 100)
        self.download_progress.setValue(0)
        self.download_progress.setVisible(False)
        self.install_online_btn = QPushButton("Download && Install Update")
        self.install_online_btn.setProperty("variant", "success")
        self.install_online_btn.setEnabled(False)
        self.install_online_btn.clicked.connect(lambda: self._install_online(auto_restart=False))
        dl_row.addWidget(self.download_progress, 1)
        dl_row.addWidget(self.install_online_btn)
        net_card.body_layout.addLayout(dl_row)
        layout.addWidget(net_card)

        # USB / Offline Update
        usb_card = SectionCard(
            "USB Drive / Offline Update",
            "Transfer updates to another PC via USB stick without needing internet access",
        )
        usb_btn_row = QHBoxLayout()
        usb_btn_row.setSpacing(10)
        self.install_usb_zip_btn = QPushButton("Install from USB / ZIP File...")
        self.install_usb_zip_btn.setProperty("variant", "primary")
        self.install_usb_zip_btn.clicked.connect(self._install_from_zip)

        self.install_usb_folder_btn = QPushButton("Install from USB Folder...")
        self.install_usb_folder_btn.clicked.connect(self._install_from_folder)

        self.create_usb_pkg_btn = QPushButton("Create USB Update Package (.zip)...")
        self.create_usb_pkg_btn.setProperty("variant", "success")
        self.create_usb_pkg_btn.clicked.connect(self._create_usb_package)

        usb_btn_row.addWidget(self.install_usb_zip_btn)
        usb_btn_row.addWidget(self.install_usb_folder_btn)
        usb_btn_row.addStretch()
        usb_btn_row.addWidget(self.create_usb_pkg_btn)
        usb_card.body_layout.addLayout(usb_btn_row)
        layout.addWidget(usb_card)

        # Update history
        hist_card = SectionCard("Update History")
        self.hist_table = QTableWidget(0, 5)
        self.hist_table.setHorizontalHeaderLabels(
            ["Applied At", "From", "To", "Source", "DB Backup"]
        )
        self.hist_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.hist_table.verticalHeader().setVisible(False)
        self.hist_table.verticalHeader().setDefaultSectionSize(32)
        self.hist_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.hist_table.setMinimumHeight(140)
        hist_card.body_layout.addWidget(self.hist_table)
        layout.addWidget(hist_card, 1)

        scroll.setWidget(container)
        outer.addWidget(scroll)

    def load_settings(self) -> None:
        """Reload synced update preferences from the database without triggering push."""
        self.auto_check_cb.blockSignals(True)
        self.auto_check_cb.setChecked(self.db.get_setting("auto_check_updates", "1") == "1")
        self.auto_check_cb.blockSignals(False)
        url_val = self.db.get_setting("update_manifest_url", "")
        if self.url_edit.text() != url_val:
            self.url_edit.setText(url_val)
        token_val = self.db.get_setting("github_token", "")
        if self.token_edit.text() != token_val:
            self.token_edit.setText(token_val)

    def _on_auto_check_toggled(self, checked: bool) -> None:
        self.db.update_settings({"auto_check_updates": "1" if checked else "0"})
        self.settings_changed.emit()

    def _save_online_settings(self) -> None:
        self.db.update_settings(
            {
                "update_manifest_url": self.url_edit.text().strip(),
                "github_token": self.token_edit.text().strip(),
                "auto_check_updates": "1" if self.auto_check_cb.isChecked() else "0",
            }
        )
        self.settings_changed.emit()
        QMessageBox.information(self, "Saved", "Online update settings saved.")

    def start_background_update_check(self) -> None:
        """Triggered silently shortly after app startup when auto-check is enabled."""
        if self.db.get_setting("auto_check_updates", "1") != "1":
            return
        url = self.db.get_setting("update_manifest_url", "").strip()
        if not url:
            return
        self._check_online(silent=True)

    def install_pending_manifest_and_restart(self, manifest: UpdateManifest) -> None:
        """Download, apply, and automatically restart from the startup update banner."""
        self._available_manifest = manifest
        self._install_online(auto_restart=True, skip_confirm=True)

    def _check_online(self, silent: bool = False) -> None:
        if (self._check_worker and self._check_worker.isRunning()) or (
            self._install_worker and self._install_worker.isRunning()
        ):
            return
        url = self.url_edit.text().strip()
        token = self.token_edit.text().strip()
        if not url:
            if not silent:
                QMessageBox.information(
                    self,
                    "Missing URL",
                    "Please enter an update manifest, GitHub release, or .zip URL first.",
                )
            return
        if not silent:
            self.db.update_settings({"update_manifest_url": url, "github_token": token})
            self.settings_changed.emit()
        self._silent_check = silent
        self.check_online_btn.setEnabled(False)
        self.install_online_btn.setEnabled(False)
        self.online_status_lbl.setText("Checking GitHub for updates...")

        self._check_worker = _CheckOnlineWorker(url, token=token, parent=self)
        self._check_worker.finished_manifest.connect(self._on_check_finished)
        self._check_worker.failed.connect(self._on_check_failed)
        self._check_worker.start()

    def _on_check_finished(self, manifest: UpdateManifest) -> None:
        self.check_online_btn.setEnabled(True)
        self._available_manifest = manifest
        self.release_notes_view.setPlainText(manifest.release_notes or "(No release notes)")

        newer = manifest.version == "Direct ZIP" or is_newer_version(manifest.version, APP_VERSION)
        if newer:
            self.online_status_lbl.setText(
                f"Update available: v{manifest.version} (current v{APP_VERSION})"
            )
            self.online_status_lbl.setProperty("textRole", "success")
            self.online_status_lbl.style().unpolish(self.online_status_lbl)
            self.online_status_lbl.style().polish(self.online_status_lbl)
            self.install_online_btn.setEnabled(True)
            skipped = self.db.get_setting("skipped_update_version", "").strip()
            if not self._silent_check or manifest.version != skipped:
                self.update_available.emit(manifest)
        else:
            self.online_status_lbl.setText(
                f"Up to date (latest v{manifest.version}, current v{APP_VERSION})."
            )
            self.online_status_lbl.setProperty("textRole", "muted")
            self.online_status_lbl.style().unpolish(self.online_status_lbl)
            self.online_status_lbl.style().polish(self.online_status_lbl)
            self.install_online_btn.setEnabled(True)

    def _on_check_failed(self, err: str) -> None:
        self.check_online_btn.setEnabled(True)
        if self._silent_check:
            self.online_status_lbl.setText("Offline or no GitHub release published yet.")
            self.online_status_lbl.setProperty("textRole", "muted")
            self.online_status_lbl.style().unpolish(self.online_status_lbl)
            self.online_status_lbl.style().polish(self.online_status_lbl)
            return
        self.online_status_lbl.setText(f"Update check failed: {err}")
        self.online_status_lbl.setProperty("textRole", "danger")
        self.online_status_lbl.style().unpolish(self.online_status_lbl)
        self.online_status_lbl.style().polish(self.online_status_lbl)

    def _install_online(self, auto_restart: bool = False, skip_confirm: bool = False) -> None:
        if self._available_manifest is None:
            return
        if self._install_worker and self._install_worker.isRunning():
            return
        if not skip_confirm:
            reply = QMessageBox.question(
                self,
                "Confirm Online Update",
                f"Download and install version {self._available_manifest.version}?\n"
                "Your database and current app files will be backed up automatically first.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        self._auto_restart_after_install = auto_restart
        self.install_online_btn.setEnabled(False)
        self.check_online_btn.setEnabled(False)
        self.download_progress.setVisible(True)
        self.download_progress.setRange(0, 0)
        self.online_status_lbl.setText("Downloading and installing update...")

        token = self.token_edit.text().strip()
        self._install_worker = _DownloadInstallWorker(
            self._available_manifest,
            self.db,
            token=token,
            parent=self,
        )
        self._install_worker.progress.connect(self._on_download_progress)
        self._install_worker.completed.connect(self._on_update_applied)
        self._install_worker.failed.connect(self._on_install_failed)
        self._install_worker.start()

    def _on_download_progress(self, done: int, total: int) -> None:
        if total > 0:
            self.download_progress.setRange(0, total)
            self.download_progress.setValue(done)

    def _on_install_failed(self, err: str) -> None:
        self._auto_restart_after_install = False
        self.install_online_btn.setEnabled(True)
        self.check_online_btn.setEnabled(True)
        self.download_progress.setVisible(False)
        self.online_status_lbl.setText(f"Install failed: {err}")
        self.online_status_lbl.setProperty("textRole", "danger")
        self.online_status_lbl.style().unpolish(self.online_status_lbl)
        self.online_status_lbl.style().polish(self.online_status_lbl)
        QMessageBox.critical(self, "Update Failed", err)

    def _install_from_zip(self) -> None:
        zip_path, _ = QFileDialog.getOpenFileName(
            self,
            "Select USB / Update ZIP Package",
            "",
            "ZIP Packages (*.zip)",
        )
        if not zip_path:
            return
        try:
            manifest = inspect_update_zip(zip_path)
        except Exception as exc:
            QMessageBox.warning(self, "Invalid Update Package", str(exc))
            return

        reply = QMessageBox.question(
            self,
            "Install USB / ZIP Update",
            f"Package Version: {manifest.version}\n"
            f"Files in Update: {manifest.file_count}\n"
            f"Notes: {manifest.release_notes}\n\n"
            "A full backup of your database and current app files will be created first.\nProceed?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        try:
            result = apply_update_from_source(zip_path, self.db, source_type="usb_zip")
            self._on_update_applied(result)
        except Exception as exc:
            QMessageBox.critical(self, "Update Failed", str(exc))

    def _install_from_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Select USB Update Folder", "")
        if not folder:
            return
        try:
            manifest = inspect_update_folder(folder)
        except Exception as exc:
            QMessageBox.warning(self, "Invalid Update Folder", str(exc))
            return

        reply = QMessageBox.question(
            self,
            "Install Update from Folder",
            f"Folder Version: {manifest.version}\n"
            f"Files in Update: {manifest.file_count}\n"
            f"Notes: {manifest.release_notes}\n\n"
            "A full backup of your database and current app files will be created first.\nProceed?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        try:
            result = apply_update_from_source(folder, self.db, source_type="usb_folder")
            self._on_update_applied(result)
        except Exception as exc:
            QMessageBox.critical(self, "Update Failed", str(exc))

    def _create_usb_package(self) -> None:
        version, ok = QInputDialog.getText(
            self,
            "USB Update Package Version",
            "Enter version number for this update package:",
            text=APP_VERSION,
        )
        if not ok or not version.strip():
            return
        notes, ok2 = QInputDialog.getText(
            self,
            "Release Notes",
            "Optional release notes for this USB package:",
            text=f"SS AUTO SPARE PARTS v{version.strip()}",
        )
        if not ok2:
            return
        save_path, _ = QFileDialog.getSaveFileName(
            self,
            "Save USB Update Package (.zip)",
            f"SS_Auto_Spare_Parts_Update_v{version.strip()}.zip",
            "ZIP Files (*.zip)",
        )
        if not save_path:
            return
        try:
            out = build_usb_update_package(save_path, version=version.strip(), release_notes=notes)
            QMessageBox.information(
                self,
                "USB Package Ready",
                f"Created portable USB update package:\n{out}\n\n"
                "Copy this .zip to your USB drive and choose 'Install from USB / ZIP File...' on the other PC.",
            )
        except Exception as exc:
            QMessageBox.critical(self, "Packaging Failed", str(exc))

    def _on_update_applied(self, result: UpdateResult) -> None:
        self._last_result = result
        self.download_progress.setVisible(False)
        self.check_online_btn.setEnabled(True)
        self.pending_restart_lbl.setText(
            f"Update to v{result.to_version} installed ({result.files_updated} files). Restart to apply."
        )
        self.pending_restart_lbl.setProperty("textRole", "success")
        self.pending_restart_lbl.style().unpolish(self.pending_restart_lbl)
        self.pending_restart_lbl.style().polish(self.pending_restart_lbl)
        self.restart_btn.setEnabled(True)
        self.db.update_settings({"skipped_update_version": ""})
        self.update_applied.emit()
        self.settings_changed.emit()
        self.refresh_history()

        if self._auto_restart_after_install:
            self._auto_restart_after_install = False
            QMessageBox.information(
                self,
                "Update Ready",
                f"Downloaded v{result.to_version} and backed up your database.\n"
                "The app will now restart to apply the update.",
            )
            self._on_restart_clicked()
            return

        QMessageBox.information(
            self,
            "Update Applied",
            f"Successfully applied update v{result.to_version} ({result.files_updated} file(s)).\n"
            f"Database backup saved at:\n{result.backup_db_path}\n\n"
            "Click 'Restart App Now' to launch the updated version.",
        )

    def _on_restart_clicked(self) -> None:
        swap_path = self._last_result.swap_script_path if self._last_result else ""
        self.restart_requested.emit(swap_path)

    def refresh_history(self) -> None:
        rows = self.db.get_update_history(limit=30)
        self.hist_table.setRowCount(len(rows))
        for r, item in enumerate(rows):
            vals = [
                item["applied_at"],
                item["from_version"],
                item["to_version"],
                item["source_type"],
                item["backup_path"],
            ]
            for c, val in enumerate(vals):
                self.hist_table.setItem(r, c, QTableWidgetItem(val))

    def shutdown(self) -> None:
        """Disconnect signals and wait briefly for update workers before exit."""
        for worker in (self._check_worker, self._install_worker):
            if worker is not None:
                try:
                    worker.blockSignals(True)
                except Exception:
                    pass
                if worker.isRunning():
                    worker.wait(5000)
