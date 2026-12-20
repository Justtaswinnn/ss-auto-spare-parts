"""Shared pytest teardown ensuring Qt widgets and native handles release before Python exit."""

from __future__ import annotations

import gc

from PySide6.QtWidgets import QApplication
import pytest


@pytest.fixture(autouse=True)
def _cleanup_qt_widgets_after_test():
    yield
    app = QApplication.instance()
    if app is not None:
        for widget in list(app.topLevelWidgets()):
            widget.close()
            widget.deleteLater()
        app.processEvents()
        app.sendPostedEvents(None, 0)
        app.processEvents()
    gc.collect()
