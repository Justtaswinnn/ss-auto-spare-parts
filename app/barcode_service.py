"""Barcode scanning services: USB Keyboard Wedge, Serial COM port, and Webcam."""

from __future__ import annotations

from dataclasses import dataclass
import threading
import time
from typing import Any

from PySide6.QtCore import QEvent, QObject, QThread, Qt, Signal
from PySide6.QtGui import QImage, QKeyEvent
from PySide6.QtWidgets import QApplication, QWidget

try:
    import serial
    import serial.tools.list_ports
except ImportError:  # pragma: no cover
    serial = None  # type: ignore[assignment]

try:
    import cv2
except ImportError:  # pragma: no cover
    cv2 = None  # type: ignore[assignment]

try:
    import zxingcpp
except ImportError:  # pragma: no cover
    zxingcpp = None  # type: ignore[assignment]


def normalize_scanned_barcode(raw: str) -> str:
    """Clean raw scanner output by removing control characters and whitespace."""
    if not raw:
        return ""
    cleaned = "".join(ch for ch in raw if ch >= " " and ch != "\x7f")
    return cleaned.strip()


def list_serial_ports() -> list[dict[str, str]]:
    """Return available serial/COM ports on the system."""
    if serial is None:
        return []
    ports = []
    for port in serial.tools.list_ports.comports():
        ports.append(
            {
                "device": port.device,
                "description": port.description or port.device,
                "hwid": port.hwid or "",
            }
        )
    return ports


def list_available_cameras(max_indices: int = 5) -> list[int]:
    """Probe camera indices 0..max_indices-1 and return available indices."""
    if cv2 is None:
        return []
    prev_level = None
    logging_mod = getattr(getattr(cv2, "utils", None), "logging", None)
    if logging_mod is not None:
        try:
            prev_level = logging_mod.getLogLevel()
            logging_mod.setLogLevel(logging_mod.LOG_LEVEL_SILENT)
        except Exception:
            prev_level = None

    found: list[int] = []
    try:
        for idx in range(max_indices):
            cap = cv2.VideoCapture(idx, cv2.CAP_DSHOW)
            if not cap.isOpened():
                cap.release()
                cap = cv2.VideoCapture(idx)
            if cap.isOpened():
                found.append(idx)
            cap.release()
    finally:
        if logging_mod is not None and prev_level is not None:
            try:
                logging_mod.setLogLevel(prev_level)
            except Exception:
                pass
    return found


@dataclass
class DecodedBarcode:
    """Represents a decoded barcode from a camera frame."""

    text: str
    format_name: str
    points: list[tuple[int, int]]


def decode_barcodes_from_frame(frame: Any) -> list[DecodedBarcode]:
    """Decode all barcodes present in a BGR/grayscale OpenCV frame."""
    if zxingcpp is None or frame is None:
        return []
    results = zxingcpp.read_barcodes(frame)
    decoded: list[DecodedBarcode] = []
    for res in results:
        text = normalize_scanned_barcode(getattr(res, "text", ""))
        if not text:
            continue
        pos = getattr(res, "position", None)
        points: list[tuple[int, int]] = []
        if pos is not None:
            for attr in ("top_left", "top_right", "bottom_right", "bottom_left"):
                pt = getattr(pos, attr, None)
                if pt is not None:
                    points.append((int(pt.x), int(pt.y)))
        fmt = str(getattr(res, "format", "Barcode")).split(".")[-1]
        decoded.append(DecodedBarcode(text=text, format_name=fmt, points=points))
    return decoded


def render_code128_qimage(code: str, width: int = 360, height: int = 110) -> QImage | None:
    """Render a Code 128 barcode into a QImage using zxing-cpp if supported."""
    cleaned = normalize_scanned_barcode(code)
    if not cleaned or zxingcpp is None:
        return None
    create_fn = getattr(zxingcpp, "create_barcode", None)
    write_img_fn = getattr(zxingcpp, "write_barcode_to_image", None)
    if create_fn is None or write_img_fn is None:
        return None
    try:
        import numpy as np

        barcode_obj = create_fn(cleaned, zxingcpp.BarcodeFormat.Code128)
        raw_img = write_img_fn(barcode_obj, scale=2, add_quiet_zones=True)
        img_array = np.asarray(raw_img, dtype=np.uint8)
        if img_array.ndim < 2:
            return None
        h, w = img_array.shape[:2]
        gray_bytes = img_array.tobytes()
        qimg = QImage(gray_bytes, w, h, w, QImage.Format.Format_Grayscale8).copy()
        return qimg.scaled(
            width,
            height,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.FastTransformation,
        )
    except Exception:
        return None


class KeyboardWedgeBuffer:
    """
    Detects rapid keystroke bursts from USB HID keyboard-wedge barcode scanners.

    Human typing typically has >90 ms intervals or shorter bursts without fast
    terminated characters; hardware scanners emit characters in <50-80 ms intervals
    ending with Return/Enter or Tab.
    """

    def __init__(self, max_inter_key_sec: float = 0.085, min_length: int = 3) -> None:
        self.max_inter_key_sec = max_inter_key_sec
        self.min_length = min_length
        self._chars: list[str] = []
        self._last_ts: float = 0.0

    def reset(self) -> None:
        self._chars.clear()
        self._last_ts = 0.0

    def feed_key(
        self,
        key: int,
        text: str,
        now: float | None = None,
    ) -> str | None:
        """Feed a key event; return completed barcode string on terminator or None."""
        ts = time.monotonic() if now is None else now

        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Tab):
            if (
                len(self._chars) >= self.min_length
                and (ts - self._last_ts) <= self.max_inter_key_sec * 2
            ):
                code = normalize_scanned_barcode("".join(self._chars))
                self.reset()
                return code if len(code) >= self.min_length else None
            self.reset()
            return None

        if not text or not text.isprintable() or text in ("\r", "\n", "\t"):
            return None

        if self._chars and (ts - self._last_ts) > self.max_inter_key_sec:
            self._chars.clear()

        self._chars.append(text)
        self._last_ts = ts
        return None


class GlobalWedgeFilter(QObject):
    """Application-level event filter capturing USB keyboard-wedge scans."""

    barcode_detected = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.enabled = True
        self._buffer = KeyboardWedgeBuffer()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if not self.enabled or event.type() != QEvent.Type.KeyPress:
            return False
        if not isinstance(event, QKeyEvent):
            return False

        # In Qt 6, application-level filters see each keystroke on QWindow, focused QWidget,
        # and ancestor widgets. Process only once at the focused widget (or active window).
        focus_w = QApplication.focusWidget()
        if focus_w is not None:
            if watched is not focus_w:
                return False
        else:
            active_w = QApplication.activeWindow()
            if active_w is not None:
                if watched is not active_w:
                    return False
            elif not isinstance(watched, QWidget):
                return False

        if event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier):
            return False

        # Skip if focus is already inside a dedicated barcode LineEdit (it handles Return itself)
        if getattr(watched, "property", None) is not None and watched.property("is_barcode_input"):
            return False

        result = self._buffer.feed_key(event.key(), event.text())
        if result:
            self.barcode_detected.emit(result)
            return True
        return False


class SerialScannerWorker(QThread):
    """Reads barcode strings from a USB Serial / Virtual COM port scanner."""

    barcode_scanned = Signal(str, str)
    status_changed = Signal(bool, str)
    error_occurred = Signal(str)

    def __init__(
        self,
        port: str,
        baudrate: int = 9600,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.port = port
        self.baudrate = baudrate
        self._stop_event = threading.Event()

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        if serial is None:
            self.error_occurred.emit("pyserial is not installed.")
            self.status_changed.emit(False, "Serial unavailable")
            return

        ser = None
        try:
            ser = serial.Serial(self.port, baudrate=self.baudrate, timeout=0.2)
            self.status_changed.emit(True, f"Connected: {self.port} @ {self.baudrate}")
            buf = ""
            while not self._stop_event.is_set():
                raw_bytes = ser.read(ser.in_waiting or 1)
                if raw_bytes:
                    chunk = raw_bytes.decode("utf-8", errors="ignore")
                    buf += chunk
                    while "\n" in buf or "\r" in buf:
                        sep_idx = min(
                            [i for i in (buf.find("\n"), buf.find("\r")) if i != -1]
                        )
                        line = buf[:sep_idx]
                        buf = buf[sep_idx + 1 :]
                        code = normalize_scanned_barcode(line)
                        if code:
                            self.barcode_scanned.emit(code, "serial")
                else:
                    # Flush scanners configured without trailing CR/LF after short idle
                    if buf:
                        code = normalize_scanned_barcode(buf)
                        buf = ""
                        if code:
                            self.barcode_scanned.emit(code, "serial")
        except Exception as exc:
            self.error_occurred.emit(f"Serial scanner error ({self.port}): {exc}")
        finally:
            if ser is not None and ser.is_open:
                ser.close()
            self.status_changed.emit(False, "Serial disconnected")


class CameraScannerWorker(QThread):
    """Captures webcam frames and decodes barcodes in real time."""

    frame_ready = Signal(QImage)
    barcode_scanned = Signal(str, str)
    status_changed = Signal(bool, str)
    error_occurred = Signal(str)

    def __init__(
        self,
        camera_index: int = 0,
        cooldown_sec: float = 1.6,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.camera_index = camera_index
        self.cooldown_sec = cooldown_sec
        self._stop_event = threading.Event()
        self._last_seen_at: dict[str, float] = {}

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        if cv2 is None or zxingcpp is None:
            self.error_occurred.emit("opencv-python or zxing-cpp is not installed.")
            self.status_changed.emit(False, "Camera unavailable")
            return

        cap = cv2.VideoCapture(self.camera_index, cv2.CAP_DSHOW)
        if not cap.isOpened():
            cap.release()
            cap = cv2.VideoCapture(self.camera_index)

        if not cap.isOpened():
            cap.release()
            self.error_occurred.emit(f"Unable to open camera #{self.camera_index}.")
            self.status_changed.emit(False, "Camera failed")
            return

        self.status_changed.emit(True, f"Camera #{self.camera_index} active")
        try:
            while not self._stop_event.is_set():
                ok, frame = cap.read()
                if not ok or frame is None:
                    self.msleep(30)
                    continue

                decoded_list = decode_barcodes_from_frame(frame)
                now = time.monotonic()
                for item in decoded_list:
                    if len(item.points) >= 2:
                        for idx in range(len(item.points)):
                            p1 = item.points[idx]
                            p2 = item.points[(idx + 1) % len(item.points)]
                            cv2.line(frame, p1, p2, (0, 220, 90), 3)
                        cv2.putText(
                            frame,
                            f"{item.text} ({item.format_name})",
                            (item.points[0][0], max(24, item.points[0][1] - 10)),
                            cv2.FONT_HERSHEY_SIMPLEX,
                            0.65,
                            (0, 220, 90),
                            2,
                        )
                    last_t = self._last_seen_at.get(item.text, -1e9)
                    if (now - last_t) >= self.cooldown_sec:
                        self._last_seen_at[item.text] = now
                        self.barcode_scanned.emit(item.text, "camera")

                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                h, w, ch = rgb.shape
                qimg = QImage(rgb.data, w, h, ch * w, QImage.Format.Format_RGB888).copy()
                self.frame_ready.emit(qimg)
                self.msleep(25)
        finally:
            cap.release()
            self.status_changed.emit(False, "Camera stopped")


_LAST_BEEP_TS: float = 0.0
_BEEP_LOCK = threading.Lock()


def play_scan_beep() -> None:
    """Play a short confirmation tone asynchronously so scans never stall the UI thread."""
    global _LAST_BEEP_TS
    now = time.monotonic()
    with _BEEP_LOCK:
        if (now - _LAST_BEEP_TS) < 0.12:
            return
        _LAST_BEEP_TS = now

    def _beep_worker() -> None:
        try:
            import winsound

            winsound.Beep(1450, 70)
        except Exception:
            pass

    threading.Thread(target=_beep_worker, daemon=True).start()
