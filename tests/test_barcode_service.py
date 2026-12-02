"""Tests for barcode normalization, keyboard-wedge buffer, and zxing-cpp roundtrip."""

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
import zxingcpp

from app.barcode_service import (
    KeyboardWedgeBuffer,
    decode_barcodes_from_frame,
    normalize_scanned_barcode,
    render_code128_qimage,
)


def test_normalize_scanned_barcode() -> None:
    assert normalize_scanned_barcode("  8901234567890\r\n") == "8901234567890"
    assert normalize_scanned_barcode("\x02SS000123\x03\t") == "SS000123"
    assert normalize_scanned_barcode("") == ""


def test_keyboard_wedge_fast_burst_vs_slow_typing() -> None:
    buf = KeyboardWedgeBuffer(max_inter_key_sec=0.08, min_length=3)

    # Fast scanner burst (<20ms per key) followed by Enter
    t = 100.0
    for ch in "SS12345":
        assert buf.feed_key(ord(ch), ch, now=t) is None
        t += 0.015
    assert buf.feed_key(Qt.Key.Key_Return, "\r", now=t) == "SS12345"

    # Slow human typing (>150ms per key) should reset and not trigger a single barcode
    t = 200.0
    for ch in "ABC":
        buf.feed_key(ord(ch), ch, now=t)
        t += 0.20
    assert buf.feed_key(Qt.Key.Key_Return, "\r", now=t) is None


def test_code128_render_and_decode_roundtrip() -> None:
    app = QApplication.instance() or QApplication([])
    assert app is not None

    qimg = render_code128_qimage("SS000042", width=360, height=110)
    assert qimg is not None
    assert not qimg.isNull()

    # Create raw zxing barcode image and verify decode_barcodes_from_frame reads it back
    barcode_obj = zxingcpp.create_barcode("SS000042", zxingcpp.BarcodeFormat.Code128)
    raw_img = zxingcpp.write_barcode_to_image(barcode_obj, scale=3, add_quiet_zones=True)
    arr = np.asarray(raw_img, dtype=np.uint8)
    decoded = decode_barcodes_from_frame(arr)
    assert len(decoded) == 1
    assert decoded[0].text == "SS000042"
