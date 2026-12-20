"""Application entry point for SS AUTO SPARE PARTS."""

from __future__ import annotations

import ctypes
import sys

from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

from app.config import APP_NAME
from app.database import DatabaseManager
from app.ui.main_window import MainWindow
from app.ui.theme import APP_STYLESHEET, get_brand_icon


def _set_windows_app_id() -> None:
    """Ensure Windows taskbar displays the custom app icon instead of Python's default."""
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "SSAutoSpareParts.StoreManager.1.0"
            )
        except Exception:
            pass


def main() -> int:
    _set_windows_app_id()
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")
    app.setFont(QFont("Segoe UI", 10))
    app.setWindowIcon(get_brand_icon())
    app.setStyleSheet(APP_STYLESHEET)

    db = DatabaseManager()
    window = MainWindow(db)
    window.show()
    try:
        return app.exec()
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()


if __name__ == "__main__":
    raise SystemExit(main())
