"""Tests for the Appearance & Themes system, live theme switching, and persistence."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QApplication

from app.config import DEFAULT_SETTINGS
from app.database import DatabaseManager
from app.models import Part
from app.ui.main_window import MainWindow
from app.ui.theme import (
    APP_STYLESHEET,
    DEFAULT_THEME_ID,
    THEMES,
    apply_app_theme,
    build_palette,
    build_stylesheet,
    get_active_theme,
    get_theme,
)


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_theme_definitions_fallback_and_stylesheet_builder() -> None:
    assert DEFAULT_SETTINGS["app_theme"] == DEFAULT_THEME_ID
    assert set(THEMES.keys()) == {
        "classic_blue",
        "midnight_dark",
        "emerald_garage",
        "amber_workshop",
        "graphite_crimson",
    }

    assert get_theme("nonexistent_theme").theme_id == DEFAULT_THEME_ID
    assert get_theme("").theme_id == DEFAULT_THEME_ID
    assert get_theme("midnight_dark").is_dark is True
    assert get_theme("emerald_garage").is_dark is False

    dark_qss = build_stylesheet("midnight_dark")
    assert "#0B1120" in dark_qss
    assert "#3B82F6" in dark_qss
    assert 'QFrame[themeCard="true"]' in APP_STYLESHEET

    dark_pal = build_palette(get_theme("midnight_dark"))
    assert dark_pal.window().color().name().lower() == "#0b1120"


def test_settings_themes_section_live_switch_persistence_and_restart(
    tmp_path: Path,
) -> None:
    app = _app()
    db_path = tmp_path / "themes_store.db"
    db = DatabaseManager(db_path)
    db.add_part(Part(barcode="THM-1", name="Test Oil Filter", quantity=1, min_stock=5, is_new=True))

    win = MainWindow(db)
    try:
        assert len(win.settings_tab._theme_cards) == len(THEMES)
        assert win.settings_tab._selected_theme_id == DEFAULT_THEME_ID
        assert win.settings_tab._theme_cards[DEFAULT_THEME_ID].property("selected") == "true"

        # Leave unsaved form text in Settings and switch to Midnight Dark live
        win.settings_tab.store_name_edit.setText("TYPING IN PROGRESS")
        assert win.settings_tab.has_unsaved_changes() is True

        win.settings_tab._theme_cards["midnight_dark"].apply_btn.click()
        app.processEvents()

        assert db.get_setting("app_theme") == "midnight_dark"
        assert get_active_theme().theme_id == "midnight_dark"
        assert "#0B1120" in app.styleSheet()
        assert win.settings_tab._theme_cards["midnight_dark"].property("selected") == "true"
        assert win.settings_tab._theme_cards["classic_blue"].property("selected") == "false"
        # Switching theme preserves active unsaved store details input
        assert win.settings_tab.store_name_edit.text() == "TYPING IN PROGRESS"

        # Switch to Forest Emerald and verify card accent/name
        win.settings_tab._on_theme_card_clicked("emerald_garage")
        app.processEvents()
        assert db.get_setting("app_theme") == "emerald_garage"
        assert "#ECFDF5" in app.styleSheet()
    finally:
        win.close()
        app.processEvents()

    # Re-opening MainWindow loads persisted emerald_garage theme automatically
    db_reopened = DatabaseManager(db_path)
    win2 = MainWindow(db_reopened)
    try:
        assert get_active_theme().theme_id == "emerald_garage"
        assert win2.settings_tab._selected_theme_id == "emerald_garage"
        assert win2.settings_tab._theme_cards["emerald_garage"].property("selected") == "true"
        assert "#ECFDF5" in app.styleSheet()
    finally:
        win2.close()
        apply_app_theme(DEFAULT_THEME_ID)
        app.processEvents()
