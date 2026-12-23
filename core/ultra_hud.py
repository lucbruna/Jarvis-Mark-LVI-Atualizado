"""JARVIS ULTRA cinematic HUD with optional webcam hand gestures.

The camera is opened only after the user explicitly launches the overlay.
MediaPipe runs in a worker thread; Qt widgets are updated only via signals.
Gestures operate this overlay and never execute destructive desktop actions.
"""
from __future__ import annotations

import faulthandler
import json
import math
import os
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

# Keep a persistent diagnostic file outside the install directory. This survives
# restarts and is writable for standard (non-admin) Windows installations.
_DIAG_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData/Local"))) / "Mark LVI" / "logs"
_DIAG_PATH = _DIAG_DIR / "ultra_diagnostics.log"
_DIAG_HANDLE = None


def write_ultra_diagnostic(message: str, exc: BaseException | None = None) -> None:
    """Append flushed ULTRA lifecycle/errors to a user-writable log."""
    global _DIAG_HANDLE
    try:
        _DIAG_DIR.mkdir(parents=True, exist_ok=True)
        if _DIAG_HANDLE is None or _DIAG_HANDLE.closed:
            _DIAG_HANDLE = _DIAG_PATH.open("a", encoding="utf-8", buffering=1)
        stamp = datetime.now().astimezone().isoformat(timespec="milliseconds")
        _DIAG_HANDLE.write(f"\n[{stamp}] {message}\n")
        if exc is not None:
            _DIAG_HANDLE.write("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))
        _DIAG_HANDLE.flush()
        os.fsync(_DIAG_HANDLE.fileno())
    except Exception:
        # Diagnostics must never become a new reason for the assistant to exit.
        pass


def _enable_ultra_crash_diagnostics() -> None:
    """Ask Windows/Python to persist fatal native and unhandled thread traces."""
    try:
        _DIAG_DIR.mkdir(parents=True, exist_ok=True)
        if _DIAG_HANDLE is None or _DIAG_HANDLE.closed:
            write_ultra_diagnostic("ULTRA diagnostic logger initialized")
        if _DIAG_HANDLE is not None:
            try:
                faulthandler.enable(file=_DIAG_HANDLE, all_threads=True)
            except Exception as exc:
                write_ultra_diagnostic("faulthandler could not be enabled", exc)
        if hasattr(threading, "excepthook"):
            previous_hook = threading.excepthook
            def _thread_hook(args):
                write_ultra_diagnostic(
                    f"UNHANDLED THREAD EXCEPTION: {args.thread.name if args.thread else 'unknown'}",
                    args.exc_value,
                )
                previous_hook(args)
            threading.excepthook = _thread_hook
    except Exception as exc:
        write_ultra_diagnostic("Failed to initialize crash diagnostics", exc)


_enable_ultra_crash_diagnostics()

from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QImage, QPainter, QPen, QRadialGradient, QDesktopServices
from PyQt6.QtCore import QUrl
from PyQt6.QtWidgets import (QWidget, QLineEdit, QPushButton, QLabel, QHBoxLayout, QVBoxLayout, QDialog, QGridLayout, QProgressBar)

try:
    import psutil
except Exception:
    psutil = None

try:
    from PyQt6.QtWebEngineWidgets import QWebEngineView
    HAVE_ULTRA_WEBENGINE = True
except Exception:
    QWebEngineView = None
    HAVE_ULTRA_WEBENGINE = False


class _HudCanvas(QWidget):
    """Canvas with a real Qt virtual paintEvent override."""

    def __init__(self, paint_callback, parent=None, click_callback=None):
        super().__init__(parent)
        self._paint_callback = paint_callback
        self._click_callback = click_callback
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        write_ultra_diagnostic("HUD canvas constructed")
        self.setMinimumHeight(300)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and callable(self._click_callback):
            self._click_callback(event)
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self, event):
        # Exceptions escaping a Qt paintEvent can terminate the whole process
        # on some PyQt6/Windows builds. Keep the optional cinematic overlay
        # isolated: show a minimal fallback frame and leave the main assistant
        # alive if any decorative drawing operation fails.
        try:
            self._paint_callback(event)
        except Exception as exc:
            write_ultra_diagnostic("EXCEPTION in _HudCanvas.paintEvent", exc)
            traceback.print_exc()
            try:
                painter = QPainter(self)
                painter.fillRect(self.rect(), QColor("#020a12"))
                painter.setPen(QColor("#ff7890"))
                painter.drawText(
                    self.rect().adjusted(24, 24, -24, -24),
                    Qt.AlignmentFlag.AlignCenter,
                    f"ULTRA HUD RENDER ERROR\n{type(exc).__name__}: {exc}",
                )
                painter.end()
            except Exception:
                pass


class _HandWorker(QThread):
    frame_ready = pyqtSignal(QImage)
    hand_update = pyqtSignal(str, float, float)
    status = pyqtSignal(str)

    def __init__(self, camera_index: int = 0):
        super().__init__()
        self.camera_index = camera_index
        self._running = True

    def stop(self, timeout_ms: int = 2500) -> bool:
        """Request shutdown and report whether the camera thread actually stopped.

        Never destroy a running QThread: the caller must keep the worker alive
        and defer closing its owning UI until the finished signal arrives.
        """
        self._running = False
        return self.wait(max(0, int(timeout_ms)))

    @staticmethod
    def _finger_up(hand, tip: int, pip: int) -> bool:
        return hand.landmark[tip].y < hand.landmark[pip].y

    def run(self):
        try:
            import cv2
            import mediapipe as mp
        except Exception as exc:
            self.status.emit(f"GESTURE ENGINE OFFLINE · install extras ({exc})")
            return

        camera_index = self.camera_index
        try:
            from core.secure_config import read_config
            cfg = read_config()
            camera_index = int(cfg.get("camera_index", camera_index))
        except Exception:
            pass
        backend = cv2.CAP_DSHOW if hasattr(cv2, "CAP_DSHOW") else 0
        cap = cv2.VideoCapture(camera_index, backend)
        if not cap.isOpened():
            self.status.emit("CAMERA UNAVAILABLE · check Windows camera permission")
            return

        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
        cap.set(cv2.CAP_PROP_FPS, 24)
        self.status.emit("VISION ONLINE · tracking hands")

        try:
            with mp.solutions.hands.Hands(
                static_image_mode=False,
                max_num_hands=1,
                model_complexity=0,
                min_detection_confidence=0.62,
                min_tracking_confidence=0.58,
            ) as hands:
                while self._running:
                    ok, frame = cap.read()
                    if not ok:
                        self.msleep(20)
                        continue
                    frame = cv2.flip(frame, 1)
                    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                    result = hands.process(rgb)
                    gesture, x, y = "none", 0.5, 0.5
                    if result.multi_hand_landmarks:
                        hand = result.multi_hand_landmarks[0]
                        lm = hand.landmark
                        x, y = float(lm[8].x), float(lm[8].y)
                        index = self._finger_up(hand, 8, 6)
                        middle = self._finger_up(hand, 12, 10)
                        ring = self._finger_up(hand, 16, 14)
                        pinky = self._finger_up(hand, 20, 18)
                        pinch = math.hypot(lm[4].x - lm[8].x, lm[4].y - lm[8].y) < 0.055
                        if pinch:
                            gesture = "PINCH"
                        elif index and middle and not ring and not pinky:
                            gesture = "PEACE"
                        elif index and middle and ring and pinky:
                            gesture = "OPEN PALM"
                        elif not index and not middle and not ring and not pinky:
                            gesture = "FIST"
                        else:
                            gesture = "TRACKING"
                    self.hand_update.emit(gesture, x, y)
                    thumb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                    h, w, _ = thumb.shape
                    image = QImage(thumb.data, w, h, 3 * w, QImage.Format.Format_RGB888).copy()
                    self.frame_ready.emit(image)
                    self.msleep(28)
        except Exception as exc:
            self.status.emit(f"VISION ERROR · {exc}")
        finally:
            cap.release()
            self.status.emit("VISION STANDBY")



class _SystemStatusDialog(QDialog):
    """Live, non-blocking hardware and OS telemetry for the ULTRA dashboard."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("JARVIS ULTRA · SYSTEM STATUS")
        self.resize(620, 430)
        self.setStyleSheet("QDialog{background:#04111c;color:#c9f8ff;} QLabel{color:#a9eefa;font:11px Consolas;} QProgressBar{background:#102638;border:1px solid #1b6078;height:13px;text-align:center;color:#d8fbff;} QProgressBar::chunk{background:#20badb;}")
        layout = QVBoxLayout(self)
        heading = QLabel("◈  LIVE SYSTEM TELEMETRY")
        heading.setStyleSheet("font:bold 16px Consolas;color:#70eaff;padding:8px;")
        layout.addWidget(heading)
        grid = QGridLayout()
        layout.addLayout(grid)
        self._values = {}
        for row, (key, title) in enumerate((
            ("cpu", "CPU"), ("memory", "RAM"), ("gpu", "GPU"),
            ("disk", "SYSTEM DISK"), ("network", "NETWORK"),
            ("temperature", "TEMPERATURE"), ("processes", "PROCESSES"),
            ("uptime", "UPTIME"),
        )):
            label = QLabel(title)
            value = QLabel("Collecting…")
            value.setStyleSheet("color:#e0fbff;font:bold 11px Consolas;")
            grid.addWidget(label, row, 0)
            grid.addWidget(value, row, 1)
            self._values[key] = value
        self._note = QLabel("Metrics are read locally. GPU/temperature depend on available drivers and sensors.")
        self._note.setWordWrap(True)
        self._note.setStyleSheet("color:#568b9d;padding:8px;")
        layout.addWidget(self._note)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh_metrics)
        self._timer.start(1500)
        self.refresh_metrics()

    def refresh_metrics(self):
        if psutil is None:
            self._values["cpu"].setText("psutil unavailable")
            self._values["memory"].setText("psutil unavailable")
            return
        try:
            self._values["cpu"].setText(f"{psutil.cpu_percent(interval=None):.0f}%")
            mem = psutil.virtual_memory()
            self._values["memory"].setText(f"{mem.percent:.0f}%  ·  {mem.used / 1024**3:.1f} / {mem.total / 1024**3:.1f} GB")
            disk = psutil.disk_usage(str(Path.home().anchor or "/"))
            self._values["disk"].setText(f"{disk.percent:.0f}% used  ·  {disk.free / 1024**3:.1f} GB free")
            self._values["processes"].setText(str(len(psutil.pids())))
            boot = max(0, int(time.time() - psutil.boot_time()))
            self._values["uptime"].setText(f"{boot // 86400}d {(boot % 86400) // 3600}h {(boot % 3600) // 60}m")
            try:
                counters = psutil.net_io_counters()
                previous = getattr(self, "_net_previous", None)
                self._net_previous = (counters.bytes_sent, counters.bytes_recv, time.monotonic())
                if previous:
                    elapsed = max(.1, self._net_previous[2] - previous[2])
                    sent = max(0, counters.bytes_sent - previous[0]) / elapsed / 1024
                    recv = max(0, counters.bytes_recv - previous[1]) / elapsed / 1024
                    self._values["network"].setText(f"↓ {recv:.1f} KB/s  ↑ {sent:.1f} KB/s")
                else:
                    self._values["network"].setText("Sampling…")
            except Exception:
                self._values["network"].setText("Unavailable")
            self._values["gpu"].setText(self._gpu_status())
            self._values["temperature"].setText(self._temperature_status())
        except Exception as exc:
            self._note.setText(f"Telemetry error: {type(exc).__name__}: {exc}")

    @staticmethod
    def _gpu_status():
        try:
            import pynvml
            pynvml.nvmlInit()
            handle = pynvml.nvmlDeviceGetHandleByIndex(0)
            name = pynvml.nvmlDeviceGetName(handle)
            if isinstance(name, bytes):
                name = name.decode("utf-8", "replace")
            util = pynvml.nvmlDeviceGetUtilizationRates(handle).gpu
            mem = pynvml.nvmlDeviceGetMemoryInfo(handle)
            return f"{name} · {util}% · VRAM {mem.used / mem.total * 100:.0f}%"
        except Exception:
            return "NVIDIA telemetry unavailable (driver/NVML)"
    @staticmethod
    def _temperature_status():
        try:
            temps = psutil.sensors_temperatures() if hasattr(psutil, "sensors_temperatures") else {}
            values = [entry.current for group in temps.values() for entry in group if entry.current is not None]
            return f"{max(values):.0f} °C" if values else "Sensor unavailable"
        except Exception:
            return "Sensor unavailable"


class _NeuralReactorDialog(QDialog):
    """Interactive reactor view; reports observable app/host telemetry, not invented model internals."""

    def __init__(self, command_callback=None, parent=None):
        super().__init__(parent)
        self.command_callback = command_callback
        self.setWindowTitle("JARVIS ULTRA · NEURAL REACTOR")
        self.resize(640, 460)
        self.setStyleSheet("QDialog{background:#030d19;color:#c9f8ff;} QLabel{color:#a9eefa;font:11px Consolas;} QPushButton{color:#aaf5ff;background:#08283a;border:1px solid #19728c;padding:10px;font:bold 10px Consolas;} QLineEdit{color:#e0fbff;background:#061a28;border:1px solid #17627b;padding:10px;}")
        layout = QVBoxLayout(self)
        title = QLabel("◉  NEURAL REACTOR / LIVE CORE")
        title.setStyleSheet("font:bold 16px Consolas;color:#70eaff;padding:8px;")
        layout.addWidget(title)
        self._core = QLabel("CORE ONLINE · UI EVENT LOOP ACTIVE")
        self._core.setStyleSheet("font:bold 13px Consolas;color:#7df5ff;padding:16px;")
        self._core.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._core)
        self._telemetry = QLabel("Sampling host telemetry…")
        self._telemetry.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._telemetry)
        self._activity = QLabel("Assistant bridge: " + ("CONNECTED TO COMMAND CALLBACK" if callable(command_callback) else "NOT AVAILABLE"))
        self._activity.setWordWrap(True)
        layout.addWidget(self._activity)
        self._pulse = 0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._refresh)
        self._timer.start(1000)
        self._refresh()
        command_row = QHBoxLayout()
        self._command = QLineEdit()
        self._command.setPlaceholderText("Enviar uma instrução ao JARVIS…")
        self._command.returnPressed.connect(self._send)
        send = QPushButton("TRANSMIT")
        send.clicked.connect(self._send)
        command_row.addWidget(self._command, 1)
        command_row.addWidget(send)
        layout.addLayout(command_row)
        close = QPushButton("CLOSE REACTOR")
        close.clicked.connect(self.close)
        layout.addWidget(close)

    def _refresh(self):
        self._pulse = (self._pulse + 1) % 4
        if psutil is not None:
            try:
                cpu = psutil.cpu_percent(interval=None)
                ram = psutil.virtual_memory().percent
                self._telemetry.setText(f"HOST LOAD   CPU {cpu:.0f}%   ·   RAM {ram:.0f}%   ·   PID {os.getpid()}")
            except Exception:
                self._telemetry.setText(f"PROCESS {os.getpid()} · TELEMETRY LIMITED")
        else:
            self._telemetry.setText(f"PROCESS {os.getpid()} · psutil unavailable")
        self._core.setText("◉  NEURAL CORE " + "·" * (self._pulse + 1) + "\nJARVIS INTERFACE ACTIVE")

    def _send(self):
        command = self._command.text().strip()
        if not command:
            return
        if callable(self.command_callback):
            self.command_callback(command)
            self._activity.setText("Command submitted to the JARVIS assistant.")
            self._command.clear()
        else:
            self._activity.setText("Assistant command bridge is not available in this session.")


class _BrowserDialog(QDialog):
    """Embedded Qt WebEngine when installed; otherwise a clear external-browser fallback."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("JARVIS ULTRA · WEB BROWSER")
        self.resize(1050, 700)
        self.setStyleSheet("QDialog{background:#030d19;color:#c9f8ff;} QLineEdit{color:#e0fbff;background:#061a28;border:1px solid #17627b;padding:9px;} QPushButton{color:#aaf5ff;background:#08283a;border:1px solid #19728c;padding:9px;font:bold 10px Consolas;} QLabel{color:#8fcbd9;font:11px Consolas;}")
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        self._address = QLineEdit("https://www.google.com")
        self._address.returnPressed.connect(self.navigate)
        go = QPushButton("GO")
        go.clicked.connect(self.navigate)
        back = QPushButton("BACK")
        forward = QPushButton("FORWARD")
        reload_btn = QPushButton("RELOAD")
        row.addWidget(back)
        row.addWidget(forward)
        row.addWidget(self._address, 1)
        row.addWidget(reload_btn)
        row.addWidget(go)
        layout.addLayout(row)
        if HAVE_ULTRA_WEBENGINE:
            self._view = QWebEngineView(self)
            layout.addWidget(self._view, 1)
            back.clicked.connect(self._view.back)
            forward.clicked.connect(self._view.forward)
            reload_btn.clicked.connect(self._view.reload)
            self.navigate()
        else:
            self._view = None
            note = QLabel("EMBEDDED ENGINE NOT INSTALLED\n\nUse GO to open the address in your Windows default browser. The ULTRA interface remains open.")
            note.setAlignment(Qt.AlignmentFlag.AlignCenter)
            note.setWordWrap(True)
            layout.addWidget(note, 1)
            back.setEnabled(False)
            forward.setEnabled(False)
            reload_btn.setEnabled(False)
            self._note = note
        close = QPushButton("CLOSE BROWSER PANEL")
        close.clicked.connect(self.close)
        layout.addWidget(close)

    def navigate(self):
        target = self._address.text().strip()
        if not target:
            return
        if "://" not in target:
            target = "https://" + target
        url = QUrl.fromUserInput(target)
        if self._view is not None:
            self._view.setUrl(url)
        else:
            opened = QDesktopServices.openUrl(url)
            self._note.setText(
                "Opened in the default browser. Return here to enter another address."
                if opened else "Windows could not open the default browser. Check the system browser association."
            )


class UltraHudOverlay(QWidget):
    """Immersive full-screen command centre; gestures are local UI controls."""

    def __init__(self, command_callback=None, parent=None):
        super().__init__(parent)
        self.command_callback = command_callback
        self.setWindowTitle("JARVIS ULTRA · CINEMATIC COMMAND CENTER")
        self.setWindowFlags(
            Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setStyleSheet("background:#020a12;color:#b9f7ff;")
        self._worker = None
        self._camera_image = None
        self._gesture = "GESTURES OFF"
        self._status = "SYSTEM READY · PRESS ENABLE VISION"
        self._cursor = (0.5, 0.5)
        self._rotation = 0.0
        self._pulse = 0.0
        self._last_gesture = ""
        self._gesture_since = 0.0
        self._last_action = 0.0
        self._paused = False
        write_ultra_diagnostic("UltraHudOverlay.__init__ started")

        root = QVBoxLayout(self)
        root.setContentsMargins(34, 24, 34, 24)
        root.setSpacing(12)
        top = QHBoxLayout()
        brand = QLabel("◈  J.A.R.V.I.S  /  ULTRA COMMAND")
        brand.setStyleSheet("color:#72eaff;font: bold 15px 'Consolas';letter-spacing:3px;")
        top.addWidget(brand)
        top.addStretch()
        self._status_label = QLabel(self._status)
        self._status_label.setStyleSheet("color:#55cbdc;font:11px 'Consolas';")
        top.addWidget(self._status_label)
        close = QPushButton("ESC  ·  CLOSE")
        close.clicked.connect(self.close)
        close.setStyleSheet("QPushButton{color:#8cecff;background:#082433;border:1px solid #1b7792;padding:9px 16px;font:bold 10px Consolas;} QPushButton:hover{background:#10445a;}")
        top.addWidget(close)
        root.addLayout(top)

        self._canvas = _HudCanvas(self._paint_canvas, self, self._on_canvas_click)
        root.addWidget(self._canvas, 1)

        controls = QHBoxLayout()
        self._vision_btn = QPushButton("◎  ENABLE HAND TRACKING")
        self._vision_btn.clicked.connect(self.toggle_vision)
        self._vision_btn.setStyleSheet("QPushButton{color:#8cecff;background:#06202d;border:1px solid #1685a4;padding:12px;font:bold 11px Consolas;} QPushButton:hover{background:#0b3b50;}")
        controls.addWidget(self._vision_btn)
        self._command = QLineEdit()
        self._command.setPlaceholderText("Fale com o Jarvis normalmente ou digite um comando…")
        self._command.setStyleSheet("QLineEdit{color:#d7fbff;background:#04141e;border:1px solid #15536b;padding:12px;font:12px Consolas;}")
        self._command.returnPressed.connect(self._send_command)
        controls.addWidget(self._command, 1)
        send = QPushButton("TRANSMIT  ↗")
        send.clicked.connect(self._send_command)
        send.setStyleSheet("QPushButton{color:#001018;background:#54dff5;border:0;padding:12px 18px;font:bold 11px Consolas;} QPushButton:hover{background:#a1f3ff;}")
        controls.addWidget(send)
        root.addLayout(controls)

        hint = QLabel("GESTURES  ·  OPEN PALM = CURSOR   /   PINCH = SELECT   /   PEACE = STATUS   /   FIST = PAUSE TRACKING     ·     VOICE = HEY JARVIS")
        hint.setStyleSheet("color:#397d91;font:10px Consolas;")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(hint)

        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._animate)
        # The cinematic canvas is software-rendered with QPainter. A 30 FPS
        # full-screen repaint can saturate the UI thread on integrated GPUs,
        # especially at 1440p/4K. 15 FPS keeps motion visible without starving
        # the assistant's audio/UI event loop.
        self._timer.start(66)
        write_ultra_diagnostic("UltraHudOverlay.__init__ completed; animation timer started")

    def _open_module(self, module: str):
        write_ultra_diagnostic(f"Opening ULTRA module: {module}")
        if module == "system":
            dialog = _SystemStatusDialog(self)
        elif module == "reactor":
            dialog = _NeuralReactorDialog(self.command_callback, self)
        elif module == "browser":
            dialog = _BrowserDialog(self)
        else:
            return
        dialog.setModal(False)
        dialog.show()
        self._module_dialogs = getattr(self, "_module_dialogs", [])
        self._module_dialogs = [item for item in self._module_dialogs if item is not None and item.isVisible()]
        self._module_dialogs.append(dialog)

    def _on_canvas_click(self, event):
        point = event.position().toPoint()
        w, h = self._canvas.width(), self._canvas.height()
        tile_y, tile_h = int(h * .70), int(h * .20)
        tile_w = max(150, int(w * .25))
        for x, module in ((20, "system"), (int(w * .39), "reactor"), (int(w * .72), "browser")):
            rect = (x, tile_y, tile_w, tile_h)
            if rect[0] <= point.x() <= rect[0] + rect[2] and rect[1] <= point.y() <= rect[1] + rect[3]:
                self._open_module(module)
                return

    def toggle_vision(self):
        if self._worker is not None:
            if not self._worker.stop():
                self._vision_btn.setText("◌  STOPPING CAMERA…")
                self._status = "WAITING FOR CAMERA THREAD TO STOP"
                self._status_label.setText(self._status)
                return
            self._worker = None
            self._vision_btn.setText("◎  ENABLE HAND TRACKING")
            self._gesture = "GESTURES OFF"
            self._status = "VISION STANDBY"
            self._status_label.setText(self._status)
            self._canvas.update()
            return
        self._worker = _HandWorker()
        self._worker.frame_ready.connect(self._on_frame)
        self._worker.hand_update.connect(self._on_hand)
        self._worker.status.connect(self._on_status)
        self._worker.finished.connect(self._worker_finished)
        self._worker.start()
        self._vision_btn.setText("◉  DISABLE HAND TRACKING")
        self._status = "REQUESTING CAMERA"
        self._status_label.setText(self._status)

    def _worker_finished(self):
        self._worker = None
        self._vision_btn.setText("◎  ENABLE HAND TRACKING")

    def _on_frame(self, image):
        self._camera_image = image
        self._canvas.update()

    def _on_status(self, status):
        self._status = status
        self._status_label.setText(status)

    def _on_hand(self, gesture, x, y):
        self._cursor = (x, y)
        if gesture == "FIST":
            self._paused = True
        elif gesture == "OPEN PALM":
            self._paused = False
        if self._paused:
            self._gesture = "PAUSED · OPEN PALM TO RESUME"
            self._canvas.update()
            return
        self._gesture = gesture
        now = time.monotonic()
        if gesture == "PINCH" and self._last_gesture != "PINCH" and now - self._last_action > 0.65:
            self._last_action = now
            self._activate_at(x, y)
        elif gesture == "PEACE" and self._last_gesture != "PEACE" and now - self._last_action > 1.0:
            self._last_action = now
            self._status = "GESTURE RECOGNISED · SYSTEM STATUS"
            self._status_label.setText(self._status)
            self._dispatch("mostre o status do sistema")
        self._last_gesture = gesture

    def _activate_at(self, x, y):
        # Gesture selection is restricted to the three visible, read-only/action-safe HUD tiles.
        px, py = x * self._canvas.width(), y * self._canvas.height()
        w, h = self._canvas.width(), self._canvas.height()
        tile_y, tile_h = int(h * .70), int(h * .20)
        tile_w = max(150, int(w * .25))
        if py < tile_y or py > tile_y + tile_h:
            return
        for x, module in ((20, "system"), (int(w * .39), "reactor"), (int(w * .72), "browser")):
            if x <= px <= x + tile_w:
                self._open_module(module)
                return

    def _dispatch(self, command):
        if callable(self.command_callback):
            try:
                self.command_callback(command)
            except Exception as exc:
                self._on_status(f"COMMAND ERROR · {exc}")

    def _send_command(self):
        command = self._command.text().strip()
        if command:
            self._command.clear()
            self._dispatch(command)
            self._status = "COMMAND TRANSMITTED"
            self._status_label.setText(self._status)

    def _animate(self):
        # Do not spend CPU/GPU time repainting a hidden or minimised overlay.
        # Animation state resumes naturally when the window becomes visible.
        if not self.isVisible() or self.isMinimized():
            return
        self._pulse += 0.045
        if not self._paused and self._gesture in ("OPEN PALM", "TRACKING", "PINCH"):
            self._rotation += (self._cursor[0] - 0.5) * 0.035
        self._canvas.update()

    def _paint_canvas(self, event):
        p = QPainter(self._canvas)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self._canvas.width(), self._canvas.height()
        p.fillRect(0, 0, w, h, QColor("#020a12"))
        # Cinematic radial ambience and fine grid.
        grad = QRadialGradient(w * .5, h * .47, max(w, h) * .62)
        grad.setColorAt(0, QColor(0, 65, 83, 105))
        grad.setColorAt(1, QColor(0, 4, 10, 0))
        p.fillRect(0, 0, w, h, grad)
        p.setPen(QPen(QColor(18, 91, 116, 45), 1))
        for x in range(0, w, 34):
            p.drawLine(x, 0, x, h)
        for y in range(0, h, 34):
            p.drawLine(0, y, w, y)

        cx, cy = w * .5, h * .46
        radius = min(w, h) * .205
        p.setPen(QPen(QColor(0, 205, 245, 35), 1))
        for i in range(8):
            r = radius * (1.25 + i * .12 + .015 * math.sin(self._pulse + i))
            p.drawEllipse(int(cx-r), int(cy-r), int(2*r), int(2*r))
        p.save()
        p.translate(cx, cy)
        p.rotate(math.degrees(self._rotation))
        for i in range(5):
            rr = radius * (0.62 + i * .12)
            p.setPen(QPen(QColor(28, 205, 242, 180-i*22), 2 if i == 0 else 1))
            p.drawEllipse(int(-rr), int(-rr), int(2*rr), int(2*rr))
            p.drawArc(int(-rr), int(-rr), int(2*rr), int(2*rr), int((self._pulse*300+i*170)*16), int(225*16))
        p.restore()
        core = QRadialGradient(cx, cy, radius * .72)
        core.setColorAt(0, QColor(151, 250, 255, 210))
        core.setColorAt(.18, QColor(0, 184, 226, 170))
        core.setColorAt(1, QColor(0, 32, 52, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(core)
        p.drawEllipse(int(cx-radius*.72), int(cy-radius*.72), int(radius*1.44), int(radius*1.44))

        p.setFont(QFont("Consolas", 10, QFont.Weight.Bold))
        p.setPen(QColor("#9af4ff"))
        p.drawText(20, 28, "NEURAL CORE  /  ONLINE")
        p.drawText(20, 48, f"VISION: {'ACTIVE' if self._worker else 'STANDBY'}")
        p.drawText(w-205, 28, "MOTION TRACKING")
        p.drawText(w-205, 48, self._gesture[:24])
        # Three interactive tiles.
        tile_y = int(h * .70)
        for x, title, sub in ((20, "SYSTEM STATUS", "PINCH TO INSPECT"), (int(w*.39), "NEURAL REACTOR", "HAND MOTION CONTROL"), (int(w*.72), "WEB / BROWSER", "PINCH TO OPEN")):
            tw = max(150, int(w*.25))
            p.setPen(QPen(QColor(31, 160, 190, 150), 1))
            p.setBrush(QColor(2, 25, 38, 210))
            p.drawRoundedRect(x, tile_y, tw, int(h*.20), 8, 8)
            p.setPen(QColor("#7cecff"))
            p.drawText(x+14, tile_y+28, title)
            p.setPen(QColor("#397f91"))
            p.setFont(QFont("Consolas", 8))
            p.drawText(x+14, tile_y+50, sub)
            p.setFont(QFont("Consolas", 10, QFont.Weight.Bold))
        # Webcam preview in a small, privacy-visible inset.
        if self._camera_image is not None:
            target = self._camera_image.scaled(190, 132, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            p.drawImage(w-210, h-154, target)
            p.setPen(QPen(QColor("#34d9f4"), 1))
            p.drawRect(w-211, h-155, target.width()+2, target.height()+2)
        # Hand cursor; the pinching point is mirrored to the visible canvas.
        if self._worker is not None and not self._paused:
            px, py = int(self._cursor[0] * w), int(self._cursor[1] * h)
            p.setPen(QPen(QColor("#8df7ff"), 2))
            p.setBrush(QColor(0, 220, 255, 55))
            p.drawEllipse(px-14, py-14, 28, 28)
            p.drawEllipse(px-4, py-4, 8, 8)
        p.end()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event):
        write_ultra_diagnostic("UltraHudOverlay.closeEvent entered")
        # A camera backend can block inside cap.read(). If the worker has not
        # exited yet, keep this widget (and its QThread wrapper) alive and retry
        # closing only after Qt reports that the worker has finished.
        if self._worker is not None:
            worker = self._worker
            if not worker.stop():
                self._status = "WAITING FOR CAMERA TO RELEASE"
                self._status_label.setText(self._status)
                try:
                    worker.finished.disconnect(self.close)
                except (TypeError, RuntimeError):
                    pass
                worker.finished.connect(self.close)
                write_ultra_diagnostic("Overlay close deferred: camera worker still running")
                event.ignore()
                # Close may race with the signal connection: if the worker
                # exited just before connect(), finished has already fired.
                # Recheck after connecting so either the signal or this queued
                # retry closes the overlay.
                if not worker.isRunning():
                    QTimer.singleShot(0, self.close)
                return
            self._worker = None
        self._timer.stop()
        write_ultra_diagnostic("Overlay close accepted; timer stopped")
        event.accept()
