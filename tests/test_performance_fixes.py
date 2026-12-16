"""Regression tests for SQLite WAL concurrency, DPAPI caching, sync throttling, and UI responsiveness."""

from __future__ import annotations

from pathlib import Path
import sqlite3
import sys
import threading
import time
import types

import pytest
from PySide6.QtPrintSupport import QPrinterInfo
from PySide6.QtWidgets import QApplication, QMessageBox

from app import barcode_service
from app.cloud_sync import sync_database_with_gist
from app.database import DatabaseManager
from app.models import Part
from app.ui.main_window import MainWindow


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_sqlite_wal_nonblocking_reads_and_noop_update_settings(
    tmp_path: Path,
) -> None:
    db = DatabaseManager(tmp_path / "perf.db")
    conn = sqlite3.connect(db.db_path)
    mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    conn.close()
    assert str(mode).lower() == "wal"

    db.update_settings(
        {
            "sync_github_token": "ghp_perf_secret_123",
            "sync_device_name": "Counter-PC",
        }
    )
    db.add_part(Part(barcode="PERF-1", name="Clutch Disc", quantity=5))

    epoch_before = db.write_epoch
    # Re-saving identical values (including encrypted secret token) must skip disk commit completely
    for _ in range(5):
        db.update_settings(
            {
                "sync_github_token": "ghp_perf_secret_123",
                "sync_device_name": "Counter-PC",
            }
        )
    assert db.write_epoch == epoch_before

    # Changing a value updates epoch cleanly and invalidates settings cache
    db.update_settings({"sync_device_name": "Backoffice-PC"})
    assert db.write_epoch == epoch_before + 1
    assert db.get_setting("sync_device_name") == "Backoffice-PC"
    assert db.get_setting("sync_github_token") == "ghp_perf_secret_123"

    # Non-blocking WAL readers must succeed immediately even while another thread holds _db_lock
    acquired = threading.Event()
    release = threading.Event()

    def _hold_write_lock() -> None:
        with db._db_lock:
            acquired.set()
            release.wait(1.0)

    worker = threading.Thread(target=_hold_write_lock)
    worker.start()
    assert acquired.wait(timeout=1.0)
    try:
        t0 = time.perf_counter()
        parts = db.list_parts()
        ids = db.get_all_part_ids()
        snap = db.export_sync_snapshot()
        elapsed = time.perf_counter() - t0
        assert elapsed < 0.5
        assert len(parts) == 1
        assert len(ids) == 1
        assert len(snap["parts"]) == 1
    finally:
        release.set()
        worker.join(timeout=2.0)


def test_cloud_sync_304_skips_duplicate_export_via_write_epoch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = DatabaseManager(tmp_path / "sync_epoch.db")
    db.update_settings(
        {
            "sync_last_etag": '"etag-1"',
            "sync_last_status": "Up to date",
            "sync_gist_id": "gist_123",
        }
    )

    export_calls = 0
    orig_export = db.export_sync_snapshot

    def _counted_export():
        nonlocal export_calls
        export_calls += 1
        return orig_export()

    monkeypatch.setattr(db, "export_sync_snapshot", _counted_export)
    monkeypatch.setattr(
        "app.cloud_sync.fetch_gist_snapshot_conditional",
        lambda *_a, **_kw: (None, "", False, '"etag-1"', True),
    )

    outcome = sync_database_with_gist(db, token="ghp_tok", gist_id="gist_123")
    assert outcome.summary_line == "Up to date"
    assert export_calls == 1


def test_sync_tab_background_tick_skips_when_busy_and_settings_skips_hardware_rescan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app()
    db = DatabaseManager(tmp_path / "ui_perf.db")

    printer_calls = 0
    port_calls = 0

    def _fake_printers():
        nonlocal printer_calls
        printer_calls += 1
        return []

    def _fake_ports():
        nonlocal port_calls
        port_calls += 1
        return []

    monkeypatch.setattr(QPrinterInfo, "availablePrinters", staticmethod(_fake_printers))
    monkeypatch.setattr("app.ui.settings_tab.list_serial_ports", _fake_ports)
    monkeypatch.setattr("app.ui.scan_tab.list_serial_ports", _fake_ports)
    monkeypatch.setattr(QMessageBox, "information", lambda *_a, **_kw: QMessageBox.StandardButton.Ok)

    win = MainWindow(db)
    try:
        # Startup probed once; save/cloud sync reloads must NOT re-scan Windows Print Spooler or COM ports
        assert printer_calls == 1
        assert port_calls == 2  # SettingsTab.__init__ + ScanTab.__init__

        win.settings_tab.save_settings()
        win._on_cloud_sync_data_changed()
        assert printer_calls == 1
        assert port_calls == 2

        # Background timer tick while _sync_worker is busy must NOT queue _pending_resync loops
        win.sync_tab.token_edit.setText("ghp_tok")
        win.sync_tab.gist_id_edit.setText("gist_123")
        win.sync_tab.auto_sync_cb.setChecked(True)

        class _FakeRunningWorker:
            def isRunning(self) -> bool:
                return True

        win.sync_tab._sync_worker = _FakeRunningWorker()  # type: ignore[assignment]
        win.sync_tab.start_background_sync()
        assert win.sync_tab._pending_resync is False
        win.sync_tab._sync_worker = None
    finally:
        win.close()
        app.processEvents()


def test_play_scan_beep_is_non_blocking(monkeypatch: pytest.MonkeyPatch) -> None:
    called = threading.Event()

    def _slow_beep(_freq: int, _dur: int) -> None:
        time.sleep(0.15)
        called.set()

    fake_winsound = types.SimpleNamespace(Beep=_slow_beep)
    monkeypatch.setitem(sys.modules, "winsound", fake_winsound)
    monkeypatch.setattr(barcode_service, "_LAST_BEEP_TS", 0.0)

    t0 = time.perf_counter()
    barcode_service.play_scan_beep()
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.05
    assert called.wait(timeout=1.0)
