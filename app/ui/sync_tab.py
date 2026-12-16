"""Multi-PC Private GitHub Gist Cloud Sync page for SS AUTO SPARE PARTS."""

from __future__ import annotations

from datetime import datetime
import os

from PySide6.QtCore import QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.cloud_sync import (
    SyncOutcome,
    list_sync_gists,
    sync_database_with_gist,
)
from app.database import DatabaseManager
from app.ui.widgets import SectionCard

TOKEN_CREATE_URL = (
    "https://github.com/settings/tokens/new?scopes=gist&description=SS+Auto+Spare+Parts+Cloud+Sync"
)


class _SyncWorker(QThread):
    """Background worker that executes pull/merge/push against a Private GitHub Gist."""

    finished_outcome = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        db: DatabaseManager,
        token: str,
        gist_id: str,
        create_if_missing: bool = False,
        force_new: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.token = token
        self.gist_id = gist_id
        self.create_if_missing = create_if_missing
        self.force_new = force_new

    def run(self) -> None:
        try:
            outcome = sync_database_with_gist(
                self.db,
                token=self.token,
                gist_id=self.gist_id,
                create_if_missing=self.create_if_missing,
                force_new=self.force_new,
            )
            self.finished_outcome.emit(outcome)
        except Exception as exc:
            self.failed.emit(str(exc))


class _FindGistWorker(QThread):
    """Background worker to locate existing Private Sync Gists on a GitHub token."""

    found_gists = Signal(list)
    failed = Signal(str)

    def __init__(self, token: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.token = token

    def run(self) -> None:
        try:
            gists = list_sync_gists(self.token)
            self.found_gists.emit(gists)
        except Exception as exc:
            self.failed.emit(str(exc))


class SyncTab(QWidget):
    """Configure and run Private GitHub Gist synchronization across multiple store PCs."""

    sync_data_changed = Signal()
    sync_status_updated = Signal(str)
    busy_changed = Signal(bool)

    def __init__(self, db: DatabaseManager, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.db = db
        self._sync_worker: _SyncWorker | None = None
        self._find_worker: _FindGistWorker | None = None
        self._silent_sync = False
        self._sync_prompt_open = False
        self._had_sync_error = False
        self._pending_resync = False
        self._pending_silent = True

        self._auto_timer = QTimer(self)
        self._auto_timer.timeout.connect(self.start_background_sync)

        self._debounce_push_timer = QTimer(self)
        self._debounce_push_timer.setSingleShot(True)
        self._debounce_push_timer.timeout.connect(self.start_background_sync)

        self._build_ui()
        self.load_settings()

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

        # Card 1: Status & Auto-Sync
        status_card = SectionCard(
            "Multi-PC Cloud Sync Status",
            "Keep parts, stock counts, invoices, profit resets, passwords && settings synced on one Private Gist",
        )
        self.sync_now_btn = QPushButton("Sync Now")
        self.sync_now_btn.setProperty("variant", "primary")
        self.sync_now_btn.clicked.connect(lambda: self.start_sync(silent=False))
        status_card.add_header_widget(self.sync_now_btn)

        status_form = QFormLayout()
        status_form.setVerticalSpacing(10)
        status_form.setHorizontalSpacing(14)
        status_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.device_name_edit = QLineEdit()
        self.device_name_edit.setPlaceholderText("e.g. Shop Counter PC or Owner Laptop")
        self.local_counts_lbl = QLabel()
        self.local_counts_lbl.setProperty("textRole", "secondary")
        self.local_counts_lbl.setStyleSheet("font-weight: 600;")
        self.last_sync_lbl = QLabel("Never synced yet")
        self.sync_status_lbl = QLabel("Not configured")
        self.sync_status_lbl.setProperty("textRole", "muted")
        self.sync_status_lbl.setStyleSheet("font-weight: 600;")

        auto_row = QHBoxLayout()
        auto_row.setSpacing(12)
        self.auto_sync_cb = QCheckBox("Instant auto-sync everything (parts, stock, sales && settings)")
        self.auto_sync_cb.toggled.connect(self._on_auto_sync_toggled)
        self.interval_combo = QComboBox()
        self.interval_combo.addItem("Instant (Every 3 seconds)", 3)
        self.interval_combo.addItem("Fast (Every 10 seconds)", 10)
        self.interval_combo.addItem("Every 30 seconds", 30)
        self.interval_combo.addItem("Every 1 minute", 60)
        self.interval_combo.addItem("Every 5 minutes", 300)
        self.interval_combo.currentIndexChanged.connect(self._on_interval_changed)
        auto_row.addWidget(self.auto_sync_cb, 1)
        auto_row.addWidget(QLabel("Interval:"))
        auto_row.addWidget(self.interval_combo)

        status_form.addRow("This PC Name:", self.device_name_edit)
        status_form.addRow("Local Database:", self.local_counts_lbl)
        status_form.addRow("Last Sync:", self.last_sync_lbl)
        status_form.addRow("Sync Status:", self.sync_status_lbl)
        status_form.addRow("Background Sync:", auto_row)
        status_card.body_layout.addLayout(status_form)
        layout.addWidget(status_card)

        # Card 2: Private GitHub Gist Setup
        setup_card = SectionCard(
            "Private GitHub Sync Setup (Secret Gist)",
            "All store data is uploaded strictly to a Secret (Private) GitHub Gist — never to your public app repo",
        )

        guide_lbl = QLabel(
            "<b>How to connect 2 PCs in ~30 seconds:</b><br>"
            "1. Click <b>Get GitHub Token (Gist)</b>, generate a classic token (the <code>gist</code> box is pre-checked), and paste it below.<br>"
            "2. On your <b>main Store PC</b> (which already has parts), click <b>Create &amp; Upload Private Sync</b>.<br>"
            "3. On your <b>other PC</b>, paste the same token and click <b>Auto-Find Existing Sync</b> → <b>Sync Now</b>."
        )
        guide_lbl.setWordWrap(True)
        guide_lbl.setProperty("frameRole", "infoBox")
        setup_card.body_layout.addWidget(guide_lbl)

        open_token_btn = QPushButton("Get GitHub Token (Gist)")
        open_token_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(TOKEN_CREATE_URL)))
        setup_card.add_header_widget(open_token_btn)

        setup_form = QFormLayout()
        setup_form.setVerticalSpacing(10)
        setup_form.setHorizontalSpacing(14)
        setup_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        token_row = QHBoxLayout()
        token_row.setSpacing(8)
        self.token_edit = QLineEdit()
        self.token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.token_edit.setPlaceholderText("ghp_... or github_pat_... (with Gist permission)")
        self.show_token_btn = QPushButton("Show")
        self.show_token_btn.setCheckable(True)
        self.show_token_btn.toggled.connect(
            lambda checked: (
                self.token_edit.setEchoMode(
                    QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
                ),
                self.show_token_btn.setText("Hide" if checked else "Show"),
            )
        )
        self.find_gist_btn = QPushButton("Auto-Find Existing Sync")
        self.find_gist_btn.clicked.connect(self._find_existing_gist)
        token_row.addWidget(self.token_edit, 1)
        token_row.addWidget(self.show_token_btn)
        token_row.addWidget(self.find_gist_btn)

        gist_row = QHBoxLayout()
        gist_row.setSpacing(8)
        self.gist_id_edit = QLineEdit()
        self.gist_id_edit.setPlaceholderText("Auto-created on Store PC, or paste Sync Gist ID / URL")
        copy_id_btn = QPushButton("Copy ID")
        copy_id_btn.clicked.connect(self._copy_gist_id)
        save_cfg_btn = QPushButton("Save Config")
        save_cfg_btn.clicked.connect(self._save_config_clicked)
        gist_row.addWidget(self.gist_id_edit, 1)
        gist_row.addWidget(copy_id_btn)
        gist_row.addWidget(save_cfg_btn)

        setup_form.addRow("GitHub Token:", token_row)
        setup_form.addRow("Private Gist ID:", gist_row)
        setup_card.body_layout.addLayout(setup_form)

        action_row = QHBoxLayout()
        action_row.setSpacing(10)
        self.create_sync_btn = QPushButton("First-Time Setup: Create && Upload Private Sync")
        self.create_sync_btn.setProperty("variant", "success")
        self.create_sync_btn.clicked.connect(lambda: self.start_sync(silent=False, create_if_missing=True))
        self.pull_sync_btn = QPushButton("Connect && Pull Store Data")
        self.pull_sync_btn.setProperty("variant", "primary")
        self.pull_sync_btn.clicked.connect(lambda: self.start_sync(silent=False, create_if_missing=False))
        action_row.addWidget(self.create_sync_btn)
        action_row.addWidget(self.pull_sync_btn)
        action_row.addStretch()
        setup_card.body_layout.addLayout(action_row)
        layout.addWidget(setup_card)

        # Card 3: Sync Activity Log
        log_card = SectionCard("Recent Sync Activity", "Shows changes merged between PCs")
        self.log_view = QTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMinimumHeight(140)
        self.log_view.setPlaceholderText("Cloud sync events will appear here...")
        log_card.body_layout.addWidget(self.log_view)
        layout.addWidget(log_card, 1)

        scroll.setWidget(container)
        outer.addWidget(scroll)

    def refresh_local_summary(self) -> None:
        summary = self.db.get_dashboard_summary()
        parts_count = int(summary["total_skus"])
        units_count = int(summary["total_units"])
        invs_count = len(self.db.list_invoices(limit=10000))
        self.local_counts_lbl.setText(f"{parts_count} parts ({units_count} total units) • {invs_count} invoices")

    def load_settings(self) -> None:
        s = self.db.get_settings()
        self.device_name_edit.setText(s.get("sync_device_name", ""))
        self.token_edit.setText(s.get("sync_github_token", ""))
        self.gist_id_edit.setText(s.get("sync_gist_id", ""))
        self.last_sync_lbl.setText(s.get("sync_last_at", "") or "Never synced yet")

        status_text = s.get("sync_last_status", "Not configured") or "Not configured"
        self._set_status_badge(status_text, "#059669" if "Up to date" in status_text or "Pulled" in status_text or "Created" in status_text or "Uploaded" in status_text else "#4B5563")

        auto_enabled = s.get("sync_auto_enabled", "1") == "1"
        self.auto_sync_cb.blockSignals(True)
        self.auto_sync_cb.setChecked(auto_enabled)
        self.auto_sync_cb.blockSignals(False)

        interval_sec = int(s.get("sync_interval_seconds", "3") or 3)
        idx = self.interval_combo.findData(interval_sec)
        self.interval_combo.blockSignals(True)
        self.interval_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.interval_combo.blockSignals(False)

        self.refresh_local_summary()
        self._configure_auto_timer()

    def _save_form_settings(self) -> tuple[str, str]:
        token = self.token_edit.text().strip()
        gist_id = self.gist_id_edit.text().strip()
        device_name = self.device_name_edit.text().strip() or "Store PC"
        interval_sec = int(self.interval_combo.currentData() or 3)
        self.db.update_settings(
            {
                "sync_device_name": device_name,
                "sync_github_token": token,
                "sync_gist_id": gist_id,
                "sync_auto_enabled": "1" if self.auto_sync_cb.isChecked() else "0",
                "sync_interval_seconds": str(interval_sec),
            }
        )
        return token, gist_id

    def _save_config_clicked(self) -> None:
        self._save_form_settings()
        self._configure_auto_timer()
        QMessageBox.information(self, "Saved", "Cloud Sync settings have been saved.")

    def _on_auto_sync_toggled(self, checked: bool) -> None:
        self.db.update_settings({"sync_auto_enabled": "1" if checked else "0"})
        self._configure_auto_timer()
        if checked:
            self.start_background_sync()

    def _on_interval_changed(self) -> None:
        interval_sec = int(self.interval_combo.currentData() or 3)
        self.db.update_settings({"sync_interval_seconds": str(interval_sec)})
        self._configure_auto_timer()
        self.schedule_debounced_push()

    def _sync_interval_widget_from_db(self) -> None:
        interval_sec = int(self.db.get_setting("sync_interval_seconds", "3") or 3)
        idx = self.interval_combo.findData(interval_sec)
        self.interval_combo.blockSignals(True)
        self.interval_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.interval_combo.blockSignals(False)

    def _configure_auto_timer(self) -> None:
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            self._auto_timer.stop()
            return
        if self.auto_sync_cb.isChecked() and self.token_edit.text().strip() and self.gist_id_edit.text().strip():
            interval_ms = max(3, int(self.interval_combo.currentData() or 3)) * 1000
            self._auto_timer.start(interval_ms)
        else:
            self._auto_timer.stop()

    def schedule_debounced_push(self) -> None:
        """Queue an almost-instant cloud sync right after local inventory or sales edits."""
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            return
        if not self.auto_sync_cb.isChecked():
            return
        if not self.token_edit.text().strip() or not self.gist_id_edit.text().strip():
            return
        self._debounce_push_timer.start(200)

    def start_background_sync(self) -> None:
        """Run a silent pull/merge/push sync when auto-sync and credentials are configured."""
        if not self.auto_sync_cb.isChecked():
            return
        if (
            (self._sync_worker and self._sync_worker.isRunning())
            or (self._find_worker and self._find_worker.isRunning())
            or self._sync_prompt_open
        ):
            return
        if not self.token_edit.text().strip() or not self.gist_id_edit.text().strip():
            return
        self.start_sync(silent=True, create_if_missing=False)

    def _copy_gist_id(self) -> None:
        gist_id = self.gist_id_edit.text().strip()
        if not gist_id:
            QMessageBox.information(self, "No Gist ID", "Create or find a Private Sync Gist first.")
            return
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(gist_id)
        self._append_log(f"Copied Private Sync Gist ID to clipboard: {gist_id}")

    def _set_busy(self, busy: bool) -> None:
        if busy:
            self._auto_timer.stop()
        for btn in (self.sync_now_btn, self.create_sync_btn, self.pull_sync_btn, self.find_gist_btn):
            btn.setEnabled(not busy)
        self.busy_changed.emit(busy)

    def _set_status_badge(self, text: str, color: str, announce: bool = True) -> None:
        from app.ui.theme import get_active_theme

        t = get_active_theme()
        color_map = {
            "#059669": t.success_text,
            "#DC2626": t.danger,
            "#2563EB": t.accent,
            "#B45309": t.warning,
            "#4B5563": t.text_muted,
        }
        resolved = color_map.get(color, color)
        self.sync_status_lbl.setText(text)
        self.sync_status_lbl.setStyleSheet(f"color: {resolved}; font-weight: 600;")
        if announce:
            self.sync_status_updated.emit(text)

    def _append_log(self, message: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.log_view.append(f"[{stamp}] {message}")

    def _find_existing_gist(self) -> None:
        if (self._find_worker and self._find_worker.isRunning()) or (
            self._sync_worker and self._sync_worker.isRunning()
        ):
            return
        token = self.token_edit.text().strip()
        if not token:
            QMessageBox.warning(self, "Token Required", "Paste your GitHub Token first, then click Auto-Find.")
            return
        self._save_form_settings()
        self._set_busy(True)
        self._set_status_badge("Searching GitHub for your Private Sync Gist...", "#2563EB")
        self._find_worker = _FindGistWorker(token, parent=self)
        self._find_worker.found_gists.connect(self._on_find_success)
        self._find_worker.failed.connect(self._on_find_failed)
        self._find_worker.start()

    def _on_find_success(self, gists: list) -> None:
        self._set_busy(False)
        self._had_sync_error = False
        if not gists:
            self._pending_resync = False
            self._pending_silent = True
            self._set_status_badge("No Private Sync Gist found on this token yet.", "#B45309")
            QMessageBox.information(
                self,
                "Not Found",
                "No Private Sync Gist was found on this GitHub account yet.\n"
                "On your main Store PC, click 'First-Time Setup: Create & Upload Private Sync'.",
            )
            return
        best = gists[0]
        self.gist_id_edit.setText(best.gist_id)
        self._save_form_settings()
        self._configure_auto_timer()
        self._set_status_badge(f"Connected to Private Sync Gist ({best.gist_id[:8]}...)", "#059669")
        self._append_log(f"Found Private Sync Gist: {best.gist_id} ({best.description})")
        QMessageBox.information(
            self,
            "Sync Gist Found",
            f"Found your Private Sync Gist:\n{best.gist_id}\n\nClick 'Sync Now' to pull store parts & invoices.",
        )
        if self._pending_resync:
            next_silent = self._pending_silent
            self._pending_resync = False
            self._pending_silent = True
            QTimer.singleShot(50, lambda s=next_silent: self.start_sync(silent=s))

    def _on_find_failed(self, err: str) -> None:
        self._set_busy(False)
        self._had_sync_error = True
        self._pending_resync = False
        self._pending_silent = True
        self._set_status_badge(f"Find failed: {err}", "#DC2626")
        self._append_log(f"Find error: {err}")
        QMessageBox.warning(self, "Auto-Find Failed", err)

    def start_sync(self, silent: bool = False, create_if_missing: bool = False) -> None:
        """Launch a non-blocking pull/merge/push sync cycle, queuing if already busy."""
        if (self._sync_worker and self._sync_worker.isRunning()) or (
            self._find_worker and self._find_worker.isRunning()
        ):
            self._pending_resync = True
            self._pending_silent = self._pending_silent and silent
            return
        if self._sync_prompt_open:
            return
        token, gist_id = self._save_form_settings()
        if not token:
            if not silent:
                QMessageBox.warning(
                    self,
                    "GitHub Token Required",
                    "Please paste a GitHub Token with 'gist' permission first.",
                )
            return
        force_new = False
        if create_if_missing and gist_id:
            self._sync_prompt_open = True
            try:
                reply = QMessageBox.question(
                    self,
                    "Already Configured",
                    f"A Private Gist ID is already set ({gist_id}).\n"
                    "Do you want to sync with this existing Gist instead of creating a new one?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes,
                )
            finally:
                self._sync_prompt_open = False
            if (
                (self._sync_worker and self._sync_worker.isRunning())
                or (self._find_worker and self._find_worker.isRunning())
            ):
                self._pending_resync = True
                self._pending_silent = self._pending_silent and silent
                return
            if reply == QMessageBox.StandardButton.Yes:
                create_if_missing = False
            else:
                gist_id = ""
                force_new = True
                self.gist_id_edit.clear()
                self.db.update_settings({"sync_gist_id": "", "sync_last_etag": ""})

        self._silent_sync = silent
        self._set_busy(True)
        if not silent:
            self._set_status_badge("Syncing with Private GitHub Gist...", "#2563EB")
        self._sync_worker = _SyncWorker(
            self.db,
            token=token,
            gist_id=gist_id,
            create_if_missing=create_if_missing,
            force_new=force_new,
            parent=self,
        )
        self._sync_worker.finished_outcome.connect(self._on_sync_finished)
        self._sync_worker.failed.connect(self._on_sync_failed)
        self._sync_worker.start()

    def _on_sync_finished(self, outcome: SyncOutcome) -> None:
        self._set_busy(False)
        recovered_from_error = self._had_sync_error
        self._had_sync_error = False
        self.gist_id_edit.setText(outcome.gist_id)
        self.last_sync_lbl.setText(outcome.synced_at)
        changed_or_manual = (not self._silent_sync) or outcome.pushed or outcome.pulled_changes
        self._set_status_badge(
            outcome.summary_line,
            "#059669",
            announce=changed_or_manual or recovered_from_error,
        )
        if changed_or_manual:
            self._append_log(outcome.summary_line)
            self.refresh_local_summary()
        if outcome.stats.get("settings_updated"):
            self._sync_interval_widget_from_db()
        self._configure_auto_timer()
        if (
            outcome.pulled_changes
            or outcome.stats.get("resets_added")
            or outcome.stats.get("settings_updated")
            or outcome.stats.get("profit_state_updated")
        ):
            self.sync_data_changed.emit()
        if not self._silent_sync:
            QMessageBox.information(self, "Cloud Sync Complete", outcome.summary_line)
        if self._pending_resync:
            next_silent = self._pending_silent
            self._pending_resync = False
            self._pending_silent = True
            QTimer.singleShot(50, lambda s=next_silent: self.start_sync(silent=s))

    def _on_sync_failed(self, err: str) -> None:
        self._set_busy(False)
        self._had_sync_error = True
        self._pending_resync = False
        self._pending_silent = True
        self._set_status_badge(f"Sync error: {err}", "#DC2626")
        self._append_log(f"ERROR: {err}")
        self._configure_auto_timer()
        if not self._silent_sync:
            QMessageBox.warning(self, "Cloud Sync Failed", err)

    def shutdown(self) -> None:
        """Stop timers and wait briefly for background workers before app exit."""
        self._auto_timer.stop()
        self._debounce_push_timer.stop()
        for worker in (self._sync_worker, self._find_worker):
            if worker is not None:
                try:
                    worker.blockSignals(True)
                except Exception:
                    pass
                if worker.isRunning():
                    worker.wait(5000)
