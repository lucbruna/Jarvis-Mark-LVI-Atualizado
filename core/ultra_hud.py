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
        _DIAG_HANDLE.write(f"\\n[{stamp}] {message}\\n")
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
from PyQt6.QtGui import QColor, QFont, QImage, QPainter, QPen, QRadialGradient
from PyQt6.QtWidgets import QWidget, QLineEdit, QPushButton, QLabel, QHBoxLayout, QVBoxLayout


class _HudCanvas(QWidget):
    """Canvas with a real Qt virtual paintEvent override."""

    def __init__(self, paint_callback, parent=None):
        super().__init__(parent)
        self._paint_callback = paint_callback
        write_ultra_diagnostic("HUD canvas constructed")
        self.setMinimumHeight(300)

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
                    f"ULTRA HUD RENDER ERROR\\n{type(exc).__name__}: {exc}",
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

        self._canvas = _HudCanvas(self._paint_canvas, self)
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
        if px < w * 0.34 and py > h * 0.62:
            self._dispatch("mostre o status do sistema")
        elif px > w * 0.66 and py > h * 0.62:
            self._dispatch("abra o navegador")
        else:
            self._status = "PINCH SELECT · CENTRAL REACTOR"
            self._status_label.setText(self._status)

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
