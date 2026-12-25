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
from PyQt6.QtGui import QColor, QFont, QImage, QPainter, QPen, QRadialGradient, QLinearGradient, QPainterPath, QDesktopServices
from PyQt6.QtCore import QUrl
from PyQt6.QtWidgets import (QWidget, QLineEdit, QPushButton, QLabel, QHBoxLayout, QVBoxLayout, QDialog, QGridLayout, QProgressBar, QMessageBox)

try:
    from core.avatar import HoloAvatar
except Exception:  # Optional visual layer must never prevent ULTRA from opening.
    HoloAvatar = None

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

    def __init__(self, paint_callback, parent=None, click_callback=None, hover_callback=None):
        super().__init__(parent)
        self._paint_callback = paint_callback
        self._click_callback = click_callback
        self._hover_callback = hover_callback
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        write_ultra_diagnostic("HUD canvas constructed")
        self.setMinimumHeight(300)

    def mouseMoveEvent(self, event):
        if callable(self._hover_callback):
            self._hover_callback(event.position().toPoint())
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        if callable(self._hover_callback):
            self._hover_callback(None)
        super().leaveEvent(event)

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
        cap = None
        terminal_status_sent = False
        try:
            try:
                import cv2
                import mediapipe as mp
            except Exception as exc:
                self.status.emit(f"GESTURE ENGINE OFFLINE · install extras ({exc})")
                terminal_status_sent = True
                return

            camera_index = self.camera_index
            try:
                from core.secure_config import read_config
                cfg = read_config()
                camera_index = int(cfg.get("camera_index", camera_index))
            except Exception as exc:
                write_ultra_diagnostic("Camera index config unavailable; using default", exc)

            backend = cv2.CAP_DSHOW if hasattr(cv2, "CAP_DSHOW") else 0
            write_ultra_diagnostic(f"Camera worker opening device {camera_index} with backend {backend}")
            cap = cv2.VideoCapture(camera_index, backend)
            if cap is None or not cap.isOpened():
                self.status.emit("CAMERA UNAVAILABLE · check Windows camera permission")
                terminal_status_sent = True
                write_ultra_diagnostic(f"Camera device {camera_index} could not be opened")
                return

            cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
            cap.set(cv2.CAP_PROP_FPS, 24)
            self.status.emit("VISION ONLINE · tracking hands")
            write_ultra_diagnostic("Camera opened; hand tracking loop started")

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
            write_ultra_diagnostic("Unhandled camera/vision worker failure", exc)
            self.status.emit(f"VISION ERROR · {type(exc).__name__}: {exc}")
            terminal_status_sent = True
        finally:
            if cap is not None:
                try:
                    cap.release()
                    write_ultra_diagnostic("Camera capture released")
                except Exception as exc:
                    write_ultra_diagnostic("Camera release failed", exc)
            if not terminal_status_sent:
                self.status.emit("VISION STANDBY")



class _ExecutionSnapshotWorker(QThread):
    """Collect process and task snapshots off the Qt UI thread."""
    completed = pyqtSignal(object)

    def run(self):
        result = {"processes": None, "tasks": None, "incidents": None, "errors": []}
        try:
            from plugins import process_manager
            rows = process_manager._snapshot(with_cpu=False)
            rows.sort(key=lambda row: float(row.get("mem_mb") or 0), reverse=True)
            result["processes"] = {
                "count": len(rows),
                "top": [
                    {
                        "pid": int(row.get("pid") or 0),
                        "name": str(row.get("name") or "?")[:32],
                        "cpu": float(row.get("cpu") or 0.0),
                        "mem_mb": float(row.get("mem_mb") or 0.0),
                        "status": str(row.get("status") or "?")[:20],
                    }
                    for row in rows[:10]
                ],
            }
            try:
                from core import recovery_store
                recovery_store.resolve_incident("process_snapshot", "unavailable")
            except Exception as journal_exc:
                result["errors"].append(f"incident_journal:{type(journal_exc).__name__}")
        except Exception as exc:
            result["errors"].append(f"processes:{type(exc).__name__}")
            try:
                from core import recovery_store
                recovery_store.record_incident(
                    "process_snapshot", "unavailable",
                    f"Process enumeration failed ({type(exc).__name__}).", "error"
                )
            except Exception:
                pass
        try:
            from core import task_store
            result["tasks"] = {
                "summary": task_store.summarize_tasks(),
                "recent": task_store.list_tasks(limit=20),
            }
            try:
                from core import recovery_store
                recovery_store.resolve_incident("task_ledger", "unreadable")
            except Exception as journal_exc:
                result["errors"].append(f"incident_journal:{type(journal_exc).__name__}")
        except Exception as exc:
            result["errors"].append(f"tasks:{type(exc).__name__}")
            try:
                from core import recovery_store
                recovery_store.record_incident(
                    "task_ledger", "unreadable",
                    f"Task ledger read failed ({type(exc).__name__}).", "error"
                )
            except Exception:
                pass
        try:
            from core import recovery_store
            result["incidents"] = {
                "summary": recovery_store.summarize_incidents(),
                "recent": recovery_store.list_incidents(limit=10, status="active"),
            }
        except Exception as exc:
            result["errors"].append(f"incidents:{type(exc).__name__}")
        self.completed.emit(result)


class _SystemStatusDialog(QDialog):
    """Live, non-blocking hardware and OS telemetry for the ULTRA dashboard."""

    # NVML is a process-level client. Initializing it on every 1.5s UI refresh
    # can leak driver resources and eventually destabilize telemetry.
    _nvml_lock = threading.Lock()
    _nvml_initialized = False
    _nvml_handle = None
    _nvml_module = None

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
            ("tasks", "SCHEDULED TASKS"), ("incidents", "ACTIVE INCIDENTS"),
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
        self._tasks_button = QPushButton("OPEN EXECUTION CENTER")
        self._tasks_button.setStyleSheet(
            "QPushButton{color:#aaf5ff;background:#08283a;border:1px solid #19728c;"
            "padding:9px;font:bold 10px Consolas;} QPushButton:hover{background:#10435a;}"
        )
        self._tasks_button.clicked.connect(self._show_execution_center)
        layout.addWidget(self._tasks_button)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh_metrics)
        self._timer.start(1500)
        self._execution_worker = None
        self._execution_snapshot = None
        self._execution_timer = QTimer(self)
        self._execution_timer.timeout.connect(self._request_execution_snapshot)
        self._execution_timer.start(5000)
        self._request_execution_snapshot()
        self.refresh_metrics()

    def refresh_metrics(self):
        # Process and task snapshots are collected asynchronously below.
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

    def _request_execution_snapshot(self):
        worker = self._execution_worker
        if worker is not None and worker.isRunning():
            return
        worker = _ExecutionSnapshotWorker(self)
        self._execution_worker = worker
        worker.completed.connect(self._apply_execution_snapshot)
        worker.finished.connect(self._execution_worker_finished)
        worker.start()

    def _execution_worker_finished(self):
        worker = self._execution_worker
        if worker is not None and not worker.isRunning():
            self._execution_worker = None
            worker.deleteLater()

    def _apply_execution_snapshot(self, snapshot):
        self._execution_snapshot = snapshot
        processes = snapshot.get("processes")
        if processes is None:
            self._values["processes"].setText("Process snapshot unavailable")
        else:
            top = processes.get("top") or []
            leaders = ", ".join(
                f'{row["name"]} {row["mem_mb"]:.0f}MB' for row in top[:2]
            ) or "no process details"
            self._values["processes"].setText(
                f'{processes["count"]} active · {leaders}'
            )
        tasks = snapshot.get("tasks")
        if tasks is None:
            self._values["tasks"].setText("Task ledger unavailable")
        else:
            summary = tasks["summary"]
            self._values["tasks"].setText(
                f'{summary["total"]} total · {summary["scheduled"]} scheduled · '
                f'{summary["pending"]} pending · {summary["due_unverified"]} unverified · '
                f'{summary["failed"]} failed'
            )
        incidents = snapshot.get("incidents")
        if incidents is None:
            self._values["incidents"].setText("Incident journal unavailable")
        else:
            summary = incidents["summary"]
            self._values["incidents"].setText(
                f'{summary["active"]} active · {summary["critical"]} critical · '
                f'{summary["errors"]} errors · {summary["warnings"]} warnings'
            )
        errors = snapshot.get("errors") or []
        if errors:
            self._note.setText("Execution snapshot partial · " + ", ".join(errors))
        else:
            self._note.setText(
                "Health probes refreshed in background · incidents persist across restarts. No process is restarted automatically."
            )

    def _show_execution_center(self):
        snapshot = self._execution_snapshot or {}
        lines = ["JARVIS ULTRA · EXECUTION CENTER", ""]
        processes = snapshot.get("processes")
        if processes is None:
            lines.append("PROCESSES: unavailable")
        else:
            lines.append(f'PROCESSES: {processes["count"]} active')
            for row in processes.get("top", []):
                lines.append(
                    f'  PID {row["pid"]} · {row["name"]} · '
                    f'{row["cpu"]:.1f}% CPU · {row["mem_mb"]:.1f} MB · {row["status"]}'
                )
        lines.append("")
        tasks = snapshot.get("tasks")
        if tasks is None:
            lines.append("TASKS: local ledger unavailable")
        else:
            summary = tasks["summary"]
            lines.append(
                f'TASKS: {summary["total"]} total · {summary["scheduled"]} scheduled · '
                f'{summary["pending"]} pending · {summary["due_unverified"]} due/unverified · '
                f'{summary["failed"]} failed · {summary["cancelled"]} cancelled · '
                f'{summary["missing"]} missing'
            )
            lines.append("RECENT TASKS:")
            for item in tasks.get("recent", []):
                lines.append(
                    f'  {str(item.get("due_at") or "?")} · '
                    f'{str(item.get("status") or "unknown").upper()} · '
                    f'{str(item.get("message") or "")[:90]}'
                )
        lines.append("")
        incidents = snapshot.get("incidents")
        if incidents is None:
            lines.append("INCIDENT JOURNAL: unavailable")
        else:
            summary = incidents["summary"]
            lines.append(
                f'INCIDENTS: {summary["active"]} active · {summary["resolved"]} resolved · '
                f'{summary["critical"]} critical · {summary["errors"]} errors'
            )
            for item in incidents.get("recent", []):
                lines.append(
                    f'  [{item["severity"].upper()}] {item["component"]} · '
                    f'{item["message"]} · occurrences: {item["occurrences"]}'
                )
        QMessageBox.information(self, "JARVIS EXECUTION CENTER", "\n".join(lines))

    def closeEvent(self, event):
        self._timer.stop()
        self._execution_timer.stop()
        worker = self._execution_worker
        if worker is not None and worker.isRunning():
            if not worker.wait(1500):
                worker.finished.connect(self.close)
                event.ignore()
                # Close immediately if the worker exited between wait() and
                # connecting the finished signal.
                if not worker.isRunning():
                    QTimer.singleShot(0, self.close)
                return
        super().closeEvent(event)

    @classmethod
    def _gpu_status(cls):
        try:
            with cls._nvml_lock:
                if not cls._nvml_initialized:
                    import pynvml
                    pynvml.nvmlInit()
                    cls._nvml_module = pynvml
                    cls._nvml_handle = pynvml.nvmlDeviceGetHandleByIndex(0)
                    cls._nvml_initialized = True
                pynvml = cls._nvml_module
                handle = cls._nvml_handle
                name = pynvml.nvmlDeviceGetName(handle)
                if isinstance(name, bytes):
                    name = name.decode("utf-8", "replace")
                util = pynvml.nvmlDeviceGetUtilizationRates(handle).gpu
                mem = pynvml.nvmlDeviceGetMemoryInfo(handle)
            if not mem.total:
                return f"{name} · {util}% · VRAM unavailable"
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

    def __init__(self, command_callback=None, parent=None, security_callback=None,
                 security_status_callback=None, security_frame_callback=None,
                 security_thumbnails_callback=None, security_events_callback=None):
        super().__init__(parent)
        self.command_callback = command_callback
        self.security_callback = security_callback
        self.security_status_callback = security_status_callback
        self.security_frame_callback = security_frame_callback
        self.security_thumbnails_callback = security_thumbnails_callback
        self.security_events_callback = security_events_callback
        self._security_event_alert = None
        self._security_event_until = 0.0
        self._security_thumbnails = []
        self._security_camera_image = None
        self._security_camera_index = 0
        self._security_online_count = 0
        self._security_status = "STATUS NÃO CONSULTADO"
        self._security_watch_active = False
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
        # UI activity envelope: reacts to real user actions, then eases back
        # to idle. It is not presented as microphone amplitude or model thoughts.
        self._activity_level = 0.0
        self._activity_target = 0.0
        self._activity_mode = "IDLE"
        self._system_metrics = {"cpu": None, "ram": None, "ram_used": None, "ram_total": None}
        self._metrics_sampled_at = 0.0
        self._viseme_schedule = None
        self._viseme_shape = (0.0, 0.0, 0.0)
        self._avatar = None
        self._avatar_last_index = -1
        self._avatar_last_t = time.monotonic()
        if HoloAvatar is not None:
            try:
                self._avatar = HoloAvatar()
                write_ultra_diagnostic("ULTRA holographic face avatar initialized")
            except Exception as exc:
                self._avatar = None
                write_ultra_diagnostic("ULTRA face avatar unavailable; reactor fallback retained", exc)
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

        self._hover_tile = -1
        self._panel_intro = 0.0
        self._canvas = _HudCanvas(
            self._paint_canvas, self, self._on_canvas_click, self._on_canvas_hover
        )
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
        # Refresh local camera telemetry separately from the 15 FPS paint loop.
        self._security_timer = QTimer(self)
        self._security_timer.setInterval(2500)
        self._security_timer.timeout.connect(self._refresh_security_status)
        if callable(self.security_status_callback):
            self._refresh_security_status()
            self._security_timer.start()
        write_ultra_diagnostic("UltraHudOverlay.__init__ completed; animation timer started")

    def _refresh_security_status(self):
        """Refresh local camera counts outside the render loop."""
        if not callable(self.security_status_callback):
            self._security_status = "STATUS INDISPONÍVEL"
            self._security_watch_active = False
            self._canvas.update()
            return
        try:
            snapshot = self.security_status_callback() or {}
            total = max(0, int(snapshot.get("total", 0)))
            online = max(0, min(total, int(snapshot.get("online", 0))))
            watching = bool(snapshot.get("watching", False))
            self._security_watch_active = watching
            self._security_online_count = online
            if online:
                self._security_camera_index %= online
            else:
                self._security_camera_index = 0
            # Read a detached frame from the selected camera's existing cache;
            # this never opens another RTSP connection.
            if callable(self.security_frame_callback):
                image = self.security_frame_callback(self._security_camera_index)
                self._security_camera_image = image if image is not None and not image.isNull() else None
            if callable(self.security_thumbnails_callback):
                self._security_thumbnails = self.security_thumbnails_callback(
                    self._security_camera_index
                ) or []
            else:
                self._security_thumbnails = []
            if callable(self.security_events_callback):
                events = self.security_events_callback() or []
                if events:
                    event = events[-1]
                    labels = {
                        "person": ("PESSOA DETECTADA", "CRÍTICO"),
                        "motion": ("MOVIMENTO DETECTADO", "ATENÇÃO"),
                        "connection_lost": ("CÂMERA DESCONECTADA", "AVISO"),
                        "connection_restored": ("CONEXÃO RESTABELECIDA", "INFO"),
                        "persistence_error": ("FALHA NO HISTÓRICO", "AVISO"),
                    }
                    title, level = labels.get(str(event.get("kind") or ""), ("EVENTO DE SEGURANÇA", "INFO"))
                    camera = str(event.get("camera_name") or "CÂMERA")[:28]
                    self._security_event_alert = (title, camera, level)
                    self._security_event_until = time.monotonic() + 7.0
            if self._security_event_until <= time.monotonic():
                self._security_event_alert = None
            if total:
                state = "VIGILÂNCIA ATIVA" if watching else "EM ESPERA"
                self._security_status = f"{online:02d}/{total:02d} ONLINE · {state}"
            else:
                self._security_status = "NENHUMA CÂMERA CADASTRADA"
        except Exception as exc:
            self._security_watch_active = False
            self._security_status = f"STATUS INDISPONÍVEL · {type(exc).__name__}"
        self._canvas.update()

    def _open_module(self, module: str):
        write_ultra_diagnostic(f"Opening ULTRA module: {module}")
        if module == "system":
            dialog = _SystemStatusDialog(self)
        elif module == "reactor":
            dialog = _NeuralReactorDialog(self.command_callback, self)
        elif module == "browser":
            dialog = _BrowserDialog(self)
        elif module == "security":
            if not callable(self.security_callback):
                self._on_status("HOME SECURITY BRIDGE UNAVAILABLE")
                return
            # The camera manager is owned by MainWindow. Close the full-screen
            # HUD first so its always-on-top window cannot cover that overlay.
            callback = self.security_callback
            self.close()
            QTimer.singleShot(0, callback)
            return
        else:
            return
        dialog.setModal(False)
        dialog.show()
        self._module_dialogs = getattr(self, "_module_dialogs", [])
        self._module_dialogs = [item for item in self._module_dialogs if item is not None and item.isVisible()]
        self._module_dialogs.append(dialog)

    def _set_hover_tile(self, hovered: int, hovered_rect=None):
        """Share one focus path between mouse and hand-pointer interaction."""
        if hovered == self._hover_tile:
            return
        self._hover_tile = hovered
        # The avatar looks toward the centre of the focused glass module.
        # This is event-driven (not per-frame cursor chasing) to keep motion calm.
        if self._avatar is not None:
            try:
                if hovered_rect is None:
                    self._avatar.glance(0.0, 0.0, hold=0.8)
                else:
                    x, y, width, height = hovered_rect
                    canvas_w = max(1, self._canvas.width())
                    canvas_h = max(1, self._canvas.height())
                    dx = max(-1.0, min(1.0, ((x + width * 0.5) / canvas_w - 0.5) * 2.0))
                    dy = max(-1.0, min(1.0, ((y + height * 0.5) / canvas_h - 0.5) * 2.0))
                    self._avatar.glance(dx, dy, hold=1.6)
            except Exception as exc:
                write_ultra_diagnostic("ULTRA avatar module-glance animation failed", exc)
        self._canvas.update()

    def _on_canvas_hover(self, point):
        """Highlight the glass module under the mouse without polling."""
        hovered = -1
        hovered_rect = None
        if point is not None:
            for index, rect in enumerate(getattr(self, "_tile_rects", ())):
                x, y, width, height = rect
                if x <= point.x() <= x + width and y <= point.y() <= y + height:
                    hovered = index
                    hovered_rect = rect
                    break
        self._set_hover_tile(hovered, hovered_rect)

    def _on_canvas_click(self, event):
        point = event.position().toPoint()
        modules = ("system", "reactor", "browser", "security")
        for rect, module in zip(getattr(self, "_tile_rects", ()), modules):
            x, y, rw, rh = rect
            if x <= point.x() <= x + rw and y <= point.y() <= y + rh:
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

    def _set_activity(self, mode: str, level: float = 0.35):
        """Drive a restrained reactor response from observable UI events."""
        self._activity_mode = str(mode).upper()[:18]
        self._activity_target = max(0.0, min(1.0, float(level)))
        self._canvas.update()

    def set_voice_activity(self, state: str, level: float = 0.0):
        """Drive the reactor from measured assistant playback, never guessed audio."""
        state = str(state).upper()
        try:
            level = max(0.0, min(1.0, float(level)))
        except (TypeError, ValueError):
            level = 0.0
        if state == "SPEAKING":
            self._set_activity("VOICE", 0.22 + 0.78 * level if level > 0.015 else 0.18)
        elif state == "LISTENING":
            self._set_activity("LISTEN", 0.12)
        else:
            self._set_activity("IDLE", 0.05)

    def set_viseme_schedule(self, frames, hop: float, at: float):
        """Schedule bounded, finite phonetic frames against the playback clock.

        A malformed or unexpectedly large batch must never create an
        unbounded animation workload in the optional HUD.
        """
        try:
            clean = []
            for index, frame in enumerate(frames):
                if index >= 1500:  # 30 seconds at the normal 20 ms hop
                    break
                if len(frame) < 3:
                    continue
                values = tuple(float(v) for v in frame[:3])
                if not all(math.isfinite(v) for v in values):
                    continue
                clean.append(tuple(max(0.0, min(1.0, v)) for v in values))
            step = max(0.005, min(0.1, float(hop)))
            start = float(at)
            if clean and math.isfinite(start):
                self._viseme_schedule = (clean, step, start)
            else:
                self._viseme_shape = (0.0, 0.0, 0.0)
                self._viseme_schedule = None
        except (TypeError, ValueError, OverflowError):
            self._viseme_shape = (0.0, 0.0, 0.0)
            self._viseme_schedule = None

    def _on_status(self, status):
        self._status = status
        self._status_label.setText(status)
        lowered = str(status).lower()
        if "online" in lowered or "tracking" in lowered:
            self._set_activity("VISION", 0.62)
        elif "error" in lowered or "unavailable" in lowered or "offline" in lowered:
            self._set_activity("ATTENTION", 0.82)
        elif "standby" in lowered:
            self._set_activity("IDLE", 0.08)

    def _on_hand(self, gesture, x, y):
        self._cursor = (x, y)
        # Mirror the hand cursor's focus into the same holographic hover state
        # used by the mouse, so the face and glass cards react to real gestures.
        px = float(x) * max(1, self._canvas.width())
        py = float(y) * max(1, self._canvas.height())
        hovered, hovered_rect = -1, None
        for index, rect in enumerate(getattr(self, "_tile_rects", ())):
            rx, ry, rw, rh = rect
            if rx <= px <= rx + rw and ry <= py <= ry + rh:
                hovered, hovered_rect = index, rect
                break
        self._set_hover_tile(hovered, hovered_rect)
        if gesture == "FIST":
            self._paused = True
        elif gesture == "OPEN PALM":
            self._paused = False
        if self._paused:
            self._gesture = "PAUSED · OPEN PALM TO RESUME"
            self._canvas.update()
            return
        self._gesture = gesture
        self._set_activity("GESTURE", 0.72 if gesture in ("PINCH", "PEACE", "OPEN PALM") else 0.28)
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
        # Gesture selection uses the same live rectangles as the rendered glass panels.
        px, py = x * self._canvas.width(), y * self._canvas.height()
        modules = ("system", "reactor", "browser", "security")
        for rect, module in zip(getattr(self, "_tile_rects", ()), modules):
            rx, ry, rw, rh = rect
            if rx <= px <= rx + rw and ry <= py <= ry + rh:
                self._open_module(module)
                return

    def _dispatch(self, command) -> bool:
        """Submit only through the configured assistant bridge; report truthfully."""
        if not callable(self.command_callback):
            self._on_status("COMMAND BRIDGE UNAVAILABLE")
            return False
        self._set_activity("TRANSMIT", 1.0)
        try:
            self.command_callback(command)
            return True
        except Exception as exc:
            self._on_status(f"COMMAND ERROR · {exc}")
            return False

    def _send_command(self):
        command = self._command.text().strip()
        if command and self._dispatch(command):
            self._command.clear()
            self._status = "COMMAND SUBMITTED TO ASSISTANT"
            self._status_label.setText(self._status)

    def _animate(self):
        # Do not spend CPU/GPU time repainting a hidden or minimised overlay.
        # Animation state resumes naturally when the window becomes visible.
        if not self.isVisible() or self.isMinimized():
            return
        self._pulse += 0.045
        # Stagger the glass modules into view once, reusing the existing timer.
        self._panel_intro = min(1.0, self._panel_intro + 0.035)
        # Play the same timed phonetic frames used by the face avatar.
        schedule = self._viseme_schedule
        schedule_finished = False
        if schedule is not None:
            frames, hop, start = schedule
            index = int((time.time() - start) / hop)
            if 0 <= index < len(frames):
                self._viseme_shape = frames[index]
            elif index >= len(frames):
                # Keep the schedule alive until the avatar consumes every
                # unprocessed frame. Clearing it here silently drops the tail
                # whenever the HUD timer wakes after the final audio frame.
                self._viseme_shape = (0.0, 0.0, 0.0)
                schedule_finished = True
        # Advance the same measured face rig used by the desktop avatar.
        # Feed every scheduled viseme frame once, even if the HUD timer skips
        # over several 20 ms audio frames between paints.
        now = time.monotonic()
        avatar_dt = max(0.001, min(0.10, now - self._avatar_last_t))
        self._avatar_last_t = now
        if self._avatar is not None:
            voice_level, mouth_open, mouth_width = self._viseme_shape
            avatar_state = {
                "VOICE": "SPEAKING", "LISTEN": "LISTENING",
                "TRANSMIT": "THINKING", "ATTENTION": "THINKING",
                "IDLE": "IDLE", "VISION": "LISTENING",
                "GESTURE": "LISTENING",
            }.get(self._activity_mode, "STANDBY")
            speaking = self._activity_mode == "VOICE"
            amp = max(0.0, min(1.0, max(self._activity_level, voice_level)))
            v_seq = None
            v_hop = 0.02
            if self._viseme_schedule is not None:
                frames, v_hop, start = self._viseme_schedule
                current = int((time.time() - start) / v_hop)
                if current >= 0:
                    first = max(0, self._avatar_last_index + 1)
                    v_seq = frames[first:min(len(frames), current + 1)]
                    self._avatar_last_index = max(self._avatar_last_index, current)
            else:
                self._avatar_last_index = -1
            self._avatar.step(
                avatar_dt, amp, speaking=speaking, state=avatar_state,
                v_open=mouth_open, v_wide=mouth_width, v_level=voice_level,
                v_seq=v_seq, v_hop=v_hop,
            )
        # Retire the schedule only after the avatar has drained its tail.
        if schedule_finished:
            self._viseme_schedule = None
            self._avatar_last_index = -1
        # Sample host metrics at low frequency; never poll hardware in paintEvent.
        if now - self._metrics_sampled_at >= 1.5:
            self._refresh_system_metrics(now)
        # Smooth attack/release avoids abrupt flashes and keeps animation cheap.
        self._activity_level += (self._activity_target - self._activity_level) * 0.16
        if abs(self._activity_target - self._activity_level) < 0.012:
            self._activity_target *= 0.94
            if self._activity_target < 0.035:
                self._activity_target = 0.0
                if self._activity_level < 0.045:
                    self._activity_mode = "IDLE"
        if not self._paused and self._gesture in ("OPEN PALM", "TRACKING", "PINCH"):
            self._rotation += (self._cursor[0] - 0.5) * 0.035
        self._canvas.update()

    def _refresh_system_metrics(self, now=None):
        """Cache real host CPU/RAM readings outside the render path."""
        self._metrics_sampled_at = time.monotonic() if now is None else now
        if psutil is None:
            return
        try:
            memory = psutil.virtual_memory()
            self._system_metrics = {
                "cpu": max(0.0, min(100.0, float(psutil.cpu_percent(interval=None)))),
                "ram": max(0.0, min(100.0, float(memory.percent))),
                "ram_used": memory.used / (1024 ** 3),
                "ram_total": memory.total / (1024 ** 3),
            }
        except Exception as exc:
            write_ultra_diagnostic("ULTRA host metrics unavailable", exc)

    def _paint_canvas(self, event):
        """Render a layered holographic command bridge with lightweight QPainter 3D illusions."""
        p = QPainter(self._canvas)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        w, h = self._canvas.width(), self._canvas.height()
        if w < 2 or h < 2:
            p.end()
            return

        # Deep-space base: subtle blue-violet atmosphere and edge falloff.
        bg = QLinearGradient(0, 0, w, h)
        bg.setColorAt(0.0, QColor("#020713"))
        bg.setColorAt(0.48, QColor("#07182a"))
        bg.setColorAt(1.0, QColor("#030611"))
        p.fillRect(0, 0, w, h, bg)
        for x, y, radius, color in (
            (w*.50, h*.39, max(w,h)*.55, QColor(0, 160, 220, 36)),
            (w*.18, h*.68, max(w,h)*.28, QColor(65, 35, 180, 22)),
            (w*.84, h*.34, max(w,h)*.30, QColor(0, 220, 255, 18)),
        ):
            glow = QRadialGradient(x, y, radius)
            glow.setColorAt(0, color)
            glow.setColorAt(1, QColor(color.red(), color.green(), color.blue(), 0))
            p.fillRect(0, 0, w, h, glow)

        # Sparse star field; deterministic positions avoid random flicker.
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(72):
            sx = (i * 137 + 29) % max(1, w)
            sy = (i * 83 + 17) % max(1, int(h * .76))
            alpha = 35 + (i * 19) % 95
            p.setBrush(QColor(112, 224, 255, alpha))
            size = 1 + (i % 3 == 0)
            p.drawEllipse(sx, sy, size, size)

        # Perspective floor grid converging at the reactor horizon. The slow
        # phase drift creates parallax without expensive 3D dependencies.
        horizon = h * .60
        p.save()
        p.setClipRect(0, int(horizon), w, h)
        floor_fade = QLinearGradient(0, horizon, 0, h)
        floor_fade.setColorAt(0, QColor(0, 190, 230, 5))
        floor_fade.setColorAt(1, QColor(0, 190, 230, 45))
        p.fillRect(0, int(horizon), w, int(h-horizon), floor_fade)
        p.setPen(QPen(QColor(31, 178, 220, 32), 1))
        for i in range(-12, 13):
            bottom_x = w*.5 + i*w*.105
            p.drawLine(int(w*.5), int(horizon), int(bottom_x), h)
        grid_phase = (self._pulse * 13.0) % 1.0
        for j in range(1, 11):
            t = ((j / 10 + grid_phase * .075) % 1.0) ** 1.8
            yy = horizon + (h-horizon)*t
            p.setPen(QPen(QColor(31, 178, 220, int(10 + t*34)), 1))
            p.drawLine(0, int(yy), w, int(yy))
        p.restore()

        # Live HUD strip: real local clock and cached CPU/RAM telemetry.
        strip_y = 70
        strip_h = max(34, int(h * .052))
        strip_w = min(w - 48, 620)
        strip_x = (w - strip_w) // 2
        p.setPen(QPen(QColor(58, 205, 235, 115), 1))
        p.setBrush(QColor(3, 22, 38, 188))
        p.drawRoundedRect(strip_x, strip_y, strip_w, strip_h, 9, 9)
        metrics = getattr(self, "_system_metrics", {})
        cpu = metrics.get("cpu")
        ram = metrics.get("ram")
        ram_used, ram_total = metrics.get("ram_used"), metrics.get("ram_total")
        cpu_text = f"CPU  {cpu:.0f}%" if isinstance(cpu, (int, float)) else "CPU  --"
        ram_text = (f"RAM  {ram:.0f}%  {ram_used:.1f}/{ram_total:.1f} GB"
                    if isinstance(ram, (int, float)) and isinstance(ram_used, (int, float))
                    and isinstance(ram_total, (int, float)) else "RAM  --")
        clock_text = datetime.now().astimezone().strftime("%H:%M:%S  ·  %d/%m/%Y")
        p.setFont(QFont("Consolas", max(8, int(h * .012)), QFont.Weight.Bold))
        p.setPen(QColor("#83efff"))
        p.drawText(strip_x + 14, strip_y + int(strip_h * .65), clock_text)
        p.setPen(QColor("#8cebd4"))
        p.drawText(strip_x + int(strip_w * .48), strip_y + int(strip_h * .65), cpu_text)
        p.setPen(QColor("#c2a8ff"))
        p.drawText(strip_x + int(strip_w * .68), strip_y + int(strip_h * .65), ram_text)

        # Moving data particles and fine scan traces give the bridge depth.
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(30):
            px = (i * 173 + int(self._pulse * (18 + i % 5) * 8)) % max(1, w)
            py = (i * 97 + int(self._pulse * (10 + i % 7) * 5)) % max(1, int(h * .62))
            alpha = 28 + int(34 * (0.5 + 0.5 * math.sin(self._pulse + i)))
            p.setBrush(QColor(91, 226, 255, alpha))
            p.drawEllipse(px, py, 2 if i % 4 else 3, 2 if i % 4 else 3)

        # Header and status chips.
        p.setPen(QColor("#80efff"))
        p.setFont(QFont("Consolas", max(10, int(h*.018)), QFont.Weight.Bold))
        p.drawText(24, 30, "J.A.R.V.I.S  /  ULTRA")
        p.setPen(QColor("#5c91a8"))
        p.setFont(QFont("Consolas", max(7, int(h*.011))))
        p.drawText(25, 49, "HOLOGRAPHIC COMMAND INTERFACE     •     MARK LVI")
        p.setPen(QPen(QColor(52, 210, 240, 100), 1))
        p.setBrush(QColor(4, 28, 44, 185))
        p.drawRoundedRect(w-250, 16, 224, 42, 12, 12)
        # The top-right chip reports the current observable interaction mode,
        # not a generic always-on "active" label.
        mode = getattr(self, "_activity_mode", "IDLE")
        mode_labels = {
            "VOICE": ("VOICE OUTPUT", "#8df5ff"),
            "LISTEN": ("LISTENING", "#8debd0"),
            "TRANSMIT": ("COMMAND LINK", "#ffd98a"),
            "GESTURE": ("GESTURE CONTROL", "#b9a4ff"),
            "VISION": ("VISION LINK ACTIVE", "#7df4d4"),
            "ATTENTION": ("SYSTEM ATTENTION", "#ff9c9c"),
            "IDLE": ("VISION STANDBY" if not self._worker else "VISION LINK ACTIVE",
                     "#74cce0" if not self._worker else "#7df4d4"),
        }
        mode_label, mode_color = mode_labels.get(
            mode, ("SYSTEM " + str(mode)[:14], "#74cce0")
        )
        p.setPen(QColor(mode_color))
        p.setFont(QFont("Consolas", max(8, int(h*.013)), QFont.Weight.Bold))
        p.drawText(w-232, 42, "●  " + mode_label)

        # Reactor pedestal and volumetric glow.
        cx, cy = w*.50, h*.405
        radius = min(w*.19, h*.265)
        pedestal = QRadialGradient(cx, cy+radius*.82, radius*1.9)
        energy = max(0.0, min(1.0, getattr(self, "_activity_level", 0.0)))
        pedestal.setColorAt(0, QColor(0, 205, 255, int(48 + energy*72)))
        pedestal.setColorAt(.45, QColor(0, 115, 210, int(22 + energy*34)))
        pedestal.setColorAt(1, QColor(0, 20, 55, 0))
        p.fillRect(int(cx-radius*2), int(cy-radius), int(radius*4), int(radius*2.5), pedestal)

        # Floating concentric rings with independent motion and depth cues.
        p.save()
        p.translate(cx, cy)
        p.rotate(math.degrees(self._rotation * .55))
        for idx, scale in enumerate((1.52, 1.34, 1.16, .98)):
            rr = radius * scale
            alpha = min(230, 42 + idx*23 + int(energy*38))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(20, 205, 250, alpha), 1 if idx < 2 else 2))
            p.drawEllipse(int(-rr), int(-rr*.72), int(rr*2), int(rr*1.44))
            p.setPen(QPen(QColor(110, 245, 255, min(220, alpha+55)), 2))
            start_angle = int((self._pulse*(230 + energy*115) + idx*91) * 16)
            p.drawArc(int(-rr), int(-rr*.72), int(rr*2), int(rr*1.44), start_angle, int((105+idx*18)*16))
        p.restore()

        # Twin orbital rails: separate angular velocities and tilted planes
        # create a restrained 3D depth illusion without a GPU scene engine.
        orbit_palette = {
            "VOICE": (QColor(85, 238, 255), QColor(174, 255, 255)),
            "LISTEN": (QColor(72, 230, 190), QColor(150, 255, 222)),
            "TRANSMIT": (QColor(166, 116, 255), QColor(220, 190, 255)),
            "ATTENTION": (QColor(255, 150, 86), QColor(255, 215, 150)),
            "VISION": (QColor(90, 238, 170), QColor(175, 255, 210)),
            "GESTURE": (QColor(105, 175, 255), QColor(190, 225, 255)),
            "IDLE": (QColor(83, 222, 255), QColor(145, 166, 255)),
        }
        orbit_primary, orbit_accent = orbit_palette.get(
            self._activity_mode, orbit_palette["IDLE"]
        )
        orbit_energy = max(0.0, min(1.0, self._activity_level))
        for rail, scale, tilt, speed, direction in (
            (0, 1.42, -24, 0.31, 1),
            (1, 1.29, 31, 0.47, -1),
        ):
            orbit_r = radius * scale
            phase = math.degrees(self._rotation * speed * direction
                                  + self._pulse * (0.12 + rail * 0.05))
            p.save()
            p.translate(cx, cy)
            p.rotate(tilt)
            p.scale(1.0, 0.43 if rail == 0 else 0.34)
            p.rotate(phase)
            p.setBrush(Qt.BrushStyle.NoBrush)
            rail_color = orbit_primary if rail == 0 else orbit_accent
            rail_alpha = int(48 + orbit_energy * 75) if rail == 0 else int(35 + orbit_energy * 58)
            p.setPen(QPen(QColor(rail_color.red(), rail_color.green(),
                                 rail_color.blue(), rail_alpha), 1.4 if rail == 0 else 1.0))
            p.drawEllipse(int(-orbit_r), int(-orbit_r), int(orbit_r * 2), int(orbit_r * 2))
            p.setPen(QPen(QColor(rail_color.red(), rail_color.green(),
                                 rail_color.blue(), min(235, rail_alpha + 80)), 2.2))
            p.drawArc(int(-orbit_r), int(-orbit_r), int(orbit_r * 2),
                      int(orbit_r * 2), int((self._pulse * 130 + rail * 145) * 16),
                      (82 + rail * 24) * 16)
            node_angle = math.radians(phase + (rail * 155))
            node_x = math.cos(node_angle) * orbit_r
            node_y = math.sin(node_angle) * orbit_r
            node_radius = 3.0 + orbit_energy * 1.8
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(orbit_accent.red(), orbit_accent.green(),
                              orbit_accent.blue(), 205))
            p.drawEllipse(int(node_x - node_radius), int(node_y - node_radius),
                          int(node_radius * 2), int(node_radius * 2))
            p.restore()

        # Cinematic targeting reticle: four separated corner brackets and a
        # rotating sweep arc make the reactor feel suspended in a real HUD.
        reticle_r = radius * 1.72
        p.save()
        p.translate(cx, cy)
        p.rotate(math.degrees(self._pulse * .22))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(63, 210, 245, 72), 1))
        p.drawArc(int(-reticle_r), int(-reticle_r*.78),
                  int(reticle_r*2), int(reticle_r*1.56),
                  int((self._pulse*95) % 360 * 16), 92*16)
        p.setPen(QPen(QColor(112, 238, 255, 115), 1))
        for angle in (0, 90, 180, 270):
            p.save()
            p.rotate(angle)
            p.drawLine(int(reticle_r*.92), 0, int(reticle_r*1.02), 0)
            p.drawLine(int(reticle_r*1.02), 0, int(reticle_r*1.02), int(reticle_r*.07))
            p.restore()
        p.restore()
        # Small floating telemetry labels are deliberately descriptive, not
        # fabricated sensor readings; live values belong to System Status.
        p.setFont(QFont("Consolas", max(7, int(h*.010)), QFont.Weight.Bold))
        p.setPen(QColor(91, 198, 224, 175))
        p.drawText(int(cx-radius*2.05), int(cy-radius*.78), "CORE / FIELD")
        p.drawText(int(cx+radius*1.53), int(cy-radius*.78), "LINK / ACTIVE")
        p.setPen(QPen(QColor(47, 181, 220, 72), 1))
        p.drawLine(int(cx-radius*2.02), int(cy-radius*.70),
                   int(cx-radius*1.62), int(cy-radius*.70))
        p.drawLine(int(cx+radius*1.62), int(cy-radius*.70),
                   int(cx+radius*2.02), int(cy-radius*.70))

        # Main spherical shell: layered radial gradients, specular highlight and core.
        shell = QRadialGradient(cx-radius*.30, cy-radius*.36, radius*1.35)
        shell.setColorAt(0, QColor(160, 255, 255, min(255, 210 + int(energy*45))))
        shell.setColorAt(.16, QColor(36, 218, 255, min(255, 185 + int(energy*60))))
        shell.setColorAt(.43, QColor(8, 105, 190, min(220, 135 + int(energy*55))))
        shell.setColorAt(.78, QColor(5, 37, 93, 105))
        shell.setColorAt(1, QColor(0, 8, 30, 0))
        p.setPen(QPen(QColor(105, 245, 255, 190), 1.5))
        p.setBrush(shell)
        p.drawEllipse(int(cx-radius*.79), int(cy-radius*.79), int(radius*1.58), int(radius*1.58))
        inner = QRadialGradient(cx-radius*.12, cy-radius*.16, radius*.62)
        inner.setColorAt(0, QColor(235, 255, 255, 235))
        inner.setColorAt(.22, QColor(50, 232, 255, 210))
        inner.setColorAt(.68, QColor(0, 126, 220, 95))
        inner.setColorAt(1, QColor(0, 30, 75, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(inner)
        p.drawEllipse(int(cx-radius*.48), int(cy-radius*.48), int(radius*.96), int(radius*.96))

        # Fine energy meridians across the spherical shell.
        p.save()
        p.translate(cx, cy)
        p.rotate(math.degrees(self._pulse * .34))
        for i in range(8):
            p.save()
            p.rotate(i * 45)
            p.setPen(QPen(QColor(106, 241, 255, 48 + (i % 2) * 22), 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawArc(int(-radius*.55), int(-radius*.78), int(radius*1.1), int(radius*1.56), 0, 180*16)
            p.restore()
        p.restore()

        # Rotating segmented orbital ring and luminous nodes.
        p.save()
        p.translate(cx, cy)
        p.rotate(math.degrees(self._pulse*.42 + self._rotation))
        for i in range(12):
            angle = i * 30
            rr = radius * 1.02
            p.save()
            p.rotate(angle)
            p.setPen(QPen(QColor(103, 244, 255, 180 if i % 3 == 0 else 75), 2 if i % 3 == 0 else 1))
            p.drawLine(int(rr*.88), 0, int(rr*1.06), 0)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(137, 250, 255, 210 if i % 3 == 0 else 80))
            p.drawEllipse(int(rr*1.08)-3, -3, 6, 6)
            p.restore()
        p.restore()

        # Bright specular sweep and a subtle energy pulse at the heart.
        highlight = QRadialGradient(cx-radius*.34, cy-radius*.42, radius*.48)
        highlight.setColorAt(0, QColor(238, 255, 255, 105))
        highlight.setColorAt(.34, QColor(115, 245, 255, 35))
        highlight.setColorAt(1, QColor(115, 245, 255, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(highlight)
        p.drawEllipse(int(cx-radius*.70), int(cy-radius*.70), int(radius*1.4), int(radius*1.4))
        pulse_r = radius * (.18 + .025 * (1 + math.sin(self._pulse * 2.2)))
        p.setPen(QPen(QColor(185, 255, 255, 150), 1))
        p.setBrush(QColor(72, 230, 255, 28))
        p.drawEllipse(int(cx-pulse_r), int(cy-pulse_r), int(pulse_r*2), int(pulse_r*2))

        # The face and its energy field inherit the real assistant activity
        # mode. No inferred "thinking" is shown: only states delivered by the
        # voice bridge and observable UI events drive this palette.
        activity_palette = {
            "VOICE": (QColor(85, 238, 255), QColor(174, 255, 255)),
            "LISTEN": (QColor(72, 230, 190), QColor(150, 255, 222)),
            "TRANSMIT": (QColor(166, 116, 255), QColor(220, 190, 255)),
            "ATTENTION": (QColor(255, 150, 86), QColor(255, 215, 150)),
            "VISION": (QColor(90, 238, 170), QColor(175, 255, 210)),
            "GESTURE": (QColor(105, 175, 255), QColor(190, 225, 255)),
            "IDLE": (QColor(83, 222, 255), QColor(145, 166, 255)),
        }
        activity_primary, activity_accent = activity_palette.get(
            self._activity_mode, activity_palette["IDLE"]
        )
        energy_strength = max(0.12, min(1.0, self._activity_level))
        aura_radius = radius * (0.88 + 0.045 * energy_strength
                                + 0.012 * math.sin(self._pulse * 2.0))
        aura = QRadialGradient(cx, cy, aura_radius)
        aura.setColorAt(0.0, QColor(activity_primary.red(), activity_primary.green(),
                                    activity_primary.blue(), int(18 + 26 * energy_strength)))
        aura.setColorAt(0.58, QColor(activity_primary.red(), activity_primary.green(),
                                     activity_primary.blue(), int(10 + 15 * energy_strength)))
        aura.setColorAt(1.0, QColor(activity_primary.red(), activity_primary.green(),
                                    activity_primary.blue(), 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(aura)
        p.drawEllipse(int(cx-aura_radius), int(cy-aura_radius),
                      int(aura_radius*2), int(aura_radius*2))
        p.setPen(QPen(QColor(activity_accent.red(), activity_accent.green(),
                             activity_accent.blue(), int(65 + 120 * energy_strength)),
                      1.0 + 1.2 * energy_strength))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(int(cx-radius*.79), int(cy-radius*.79),
                      int(radius*1.58), int(radius*1.58))

        # A vertical portrait rim gives the face a distinct holographic
        # silhouette instead of letting it disappear into the reactor rings.
        portrait_rx = radius * 0.77
        portrait_ry = radius * 0.96
        p.save()
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(activity_accent.red(), activity_accent.green(),
                             activity_accent.blue(), int(38 + 42 * energy_strength)), 1.15))
        p.drawArc(int(cx - portrait_rx), int(cy - portrait_ry),
                  int(portrait_rx * 2), int(portrait_ry * 2),
                  28 * 16, 124 * 16)
        p.setPen(QPen(QColor(activity_primary.red(), activity_primary.green(),
                             activity_primary.blue(), int(28 + 38 * energy_strength)), 1.0))
        p.drawArc(int(cx - portrait_rx), int(cy - portrait_ry),
                  int(portrait_rx * 2), int(portrait_ry * 2),
                  208 * 16, 124 * 16)
        p.restore()

        # The measured human face is the foreground centrepiece. The original
        # reactor rings remain behind it as a holographic frame.
        if self._avatar is not None:
            p.save()
            try:
                self._avatar.paint(
                    p, cx, cy, radius * 0.82,
                    activity_primary, activity_accent, QColor(4, 15, 30),
                )
            finally:
                p.restore()

        # Phonetic aperture follows the scheduled PCM visemes; it is an
        # articulation cue, not a claim that the reactor is a face.
        voice_level, mouth_open, mouth_width = self._viseme_shape
        if voice_level > 0.015 and self._avatar is None:
            aperture_w = max(8, int(radius * (0.13 + mouth_width * 0.25)))
            aperture_h = max(2, int(radius * (0.012 + mouth_open * 0.095)))
            aperture_y = int(cy + radius * 0.20)
            p.setPen(QPen(QColor(168, 250, 255, int(95 + voice_level * 130)), 1.2))
            p.setBrush(QColor(0, 18, 42, int(110 + mouth_open * 90)))
            p.drawRoundedRect(int(cx - aperture_w/2), aperture_y,
                              aperture_w, aperture_h, aperture_h/2, aperture_h/2)
            p.setPen(QPen(QColor(192, 255, 255, int(80 + voice_level * 150)), 1))
            p.drawLine(int(cx - aperture_w*.28), aperture_y + aperture_h//2,
                       int(cx + aperture_w*.28), aperture_y + aperture_h//2)

        # Reactor labels and slim telemetry rails.
        p.setPen(QColor("#bafaff"))
        p.setFont(QFont("Consolas", max(9, int(h*.016)), QFont.Weight.Bold))
        p.drawText(int(cx-radius*.58), int(cy+radius*1.20), "NEURAL CORE")
        p.setPen(QColor("#55b9d3"))
        p.setFont(QFont("Consolas", max(7, int(h*.011))))
        p.drawText(int(cx-radius*.58), int(cy+radius*1.20+18), "QUANTUM INTERFACE  /  LIVE")
        for side in (-1, 1):
            bx = int(cx + side*radius*1.82)
            p.setPen(QPen(QColor(45, 185, 220, 75), 1))
            p.drawLine(bx, int(cy-radius*.72), bx, int(cy+radius*.58))
            for j in range(7):
                yy = int(cy-radius*.65 + j*radius*.19)
                width = int(radius*(.18 + ((j*7)%4)*.045))
                p.setPen(QPen(QColor(66, 216, 239, 95 if j % 2 else 170), 2))
                p.drawLine(bx, yy, bx + side*width, yy)

        # Glassmorphism information panels with inset highlights and depth shadows.
        panel_y = int(h*.665)
        panel_h = int(h*.235)
        panel_w = min(int(w*.215), 310)
        gap = int(w*.018)
        total = panel_w*4 + gap*3
        left = max(18, (w-total)//2)
        tiles = (
            ("SYSTEM STATUS", "HARDWARE  /  LIVE TELEMETRY", "OPEN SYSTEM MONITOR", "01", QColor(25, 205, 245, 210)),
            ("NEURAL REACTOR", "CORE  /  ASSISTANT BRIDGE", "OPEN REACTOR CONSOLE", "02", QColor(147, 103, 255, 220)),
            ("WEB BROWSER", "NETWORK  /  WEB ACCESS", "OPEN HOLOGRAPHIC BROWSER", "03", QColor(39, 230, 196, 210)),
            ("HOME SECURITY", "RESIDENTIAL  /  CAMERA NETWORK", "OPEN SECURITY CENTRE", "04", QColor(255, 91, 112, 220)),
        )
        # Four animated energy conduits visually connect the central reactor
        # to the glass modules. Their brightness follows observable assistant
        # activity while two restrained packets travel each path.
        p.save()
        p.setBrush(Qt.BrushStyle.NoBrush)
        conduit_energy = max(0.0, min(1.0, getattr(self, "_activity_level", 0.0)))
        for link_index, (title, subtitle, action, number, accent) in enumerate(tiles):
            target_x = left + link_index*(panel_w+gap) + panel_w*0.5
            source_x = cx + max(-radius*.68, min(radius*.68, (target_x-cx)*.45))
            source_y = cy + radius*.70
            target_y = panel_y + 3
            bend = (target_y-source_y)*.46
            conduit = QPainterPath()
            conduit.moveTo(source_x, source_y)
            conduit.cubicTo(source_x, source_y+bend,
                            target_x, target_y-bend, target_x, target_y)
            # The base filament remains visible at idle; activity gently lifts it.
            underglow_alpha = int(16 + conduit_energy * 18)
            filament_alpha = int(58 + conduit_energy * 48)
            p.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), underglow_alpha), 5.0))
            p.drawPath(conduit)
            p.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), filament_alpha), 1.15))
            p.drawPath(conduit)
            progress = (self._pulse * 0.19 + link_index * 0.25) % 1.0
            for packet_offset, packet_size in ((0.0, 1.0), (0.17, 0.68)):
                packet_progress = (progress + packet_offset) % 1.0
                node = conduit.pointAtPercent(packet_progress)
                halo_radius = 3.5 + conduit_energy * 2.0
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(accent.red(), accent.green(), accent.blue(),
                                  int((38 + conduit_energy * 42) * packet_size)))
                p.drawEllipse(int(node.x()-halo_radius), int(node.y()-halo_radius),
                              int(halo_radius*2), int(halo_radius*2))
                p.setBrush(QColor(accent.red(), accent.green(), accent.blue(),
                                  int((150 + conduit_energy * 90) * packet_size)))
                core_radius = 1.5 + conduit_energy * 0.7
                p.drawEllipse(int(node.x()-core_radius), int(node.y()-core_radius),
                              int(core_radius*2), int(core_radius*2))
        p.restore()

        self._tile_rects = []
        for i, (title, subtitle, action, number, accent) in enumerate(tiles):
            x = left + i*(panel_w+gap)
            # Each glass module floats on its own phase. The hit rectangle uses
            # the same offset as the rendered card, keeping mouse/gesture focus exact.
            float_y = math.sin(self._pulse * 0.72 + i * 1.17) * 2.4
            self._tile_rects.append((x, int(panel_y + float_y), panel_w, panel_h))
            reveal = max(0.0, min(1.0, (self._panel_intro - i*0.13) / 0.42))
            if reveal <= 0.0:
                continue
            p.save()
            p.translate(0.0, float_y)
            p.setOpacity(reveal)
            # Hover response: a restrained volumetric halo and lifted edge make
            # each module feel like an interactive holographic surface.
            if getattr(self, "_hover_tile", -1) == i:
                halo = QRadialGradient(x + panel_w*.5, panel_y + panel_h*.5, panel_w*.78)
                halo.setColorAt(0, QColor(accent.red(), accent.green(), accent.blue(), 58))
                halo.setColorAt(1, QColor(accent.red(), accent.green(), accent.blue(), 0))
                p.fillRect(x-24, panel_y-22, panel_w+48, panel_h+44, halo)
                p.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 225), 2))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(x-2, panel_y-2, panel_w+4, panel_h+4, 20, 20)
            # Multi-layer extrusion, glass body and a crisp specular bevel.
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 125))
            p.drawRoundedRect(x+7, panel_y+10, panel_w, panel_h, 18, 18)
            p.setBrush(QColor(accent.red(), accent.green(), accent.blue(), 24))
            p.drawRoundedRect(x+3, panel_y+4, panel_w, panel_h, 18, 18)
            glass = QLinearGradient(x, panel_y, x+panel_w, panel_y+panel_h)
            glass.setColorAt(0, QColor(14, 42, 69, 238))
            glass.setColorAt(.48, QColor(7, 26, 48, 224))
            glass.setColorAt(1, QColor(12, 17, 45, 238))
            p.setBrush(glass)
            p.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 135), 1.3))
            p.drawRoundedRect(x, panel_y, panel_w, panel_h, 18, 18)

            # A narrow diagonal specular reflection travels across each glass
            # surface using the existing pulse phase; clipping keeps it inside
            # the rounded module and avoids extra animation timers.
            p.save()
            p.setClipRect(x+2, panel_y+2, panel_w-4, panel_h-4)
            sheen_x = x - panel_h + ((self._pulse * 0.34 + i * 0.23) % 1.0) * (panel_w + panel_h)
            sheen = QLinearGradient(sheen_x, panel_y, sheen_x + panel_h*.62, panel_y + panel_h)
            sheen.setColorAt(0.0, QColor(190, 250, 255, 0))
            sheen.setColorAt(0.46, QColor(190, 250, 255, 0))
            sheen.setColorAt(0.5, QColor(190, 250, 255, 25))
            sheen.setColorAt(0.54, QColor(190, 250, 255, 0))
            sheen.setColorAt(1.0, QColor(190, 250, 255, 0))
            p.fillRect(x+2, panel_y+2, panel_w-4, panel_h-4, sheen)
            p.setPen(QPen(QColor(210, 250, 255, 72), 1))
            p.drawLine(x+22, panel_y+3, x+panel_w-22, panel_y+3)
            p.restore()

            if getattr(self, "_hover_tile", -1) == i:
                # A restrained scan beam makes the focused glass feel active.
                # It is clipped to the card and uses the existing animation
                # phase, so it adds no timer, polling or per-card state.
                p.save()
                p.setClipRect(x+2, panel_y+2, panel_w-4, panel_h-4)
                sweep_x = x + 12 + ((self._pulse * 0.42 + i * 0.19) % 1.0) * (panel_w - 24)
                beam = QLinearGradient(sweep_x-15, 0, sweep_x+15, 0)
                beam.setColorAt(0.0, QColor(accent.red(), accent.green(), accent.blue(), 0))
                beam.setColorAt(0.5, QColor(accent.red(), accent.green(), accent.blue(), 34))
                beam.setColorAt(1.0, QColor(accent.red(), accent.green(), accent.blue(), 0))
                p.fillRect(int(sweep_x-15), panel_y+3, 30, panel_h-6, beam)
                p.restore()
                # Corner brackets reinforce that this module has keyboard,
                # mouse and hand-pointer focus without changing click semantics.
                p.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 235), 2))
                corner = 13
                for cx, cy, sx, sy in (
                    (x+5, panel_y+5, 1, 1),
                    (x+panel_w-5, panel_y+5, -1, 1),
                    (x+5, panel_y+panel_h-5, 1, -1),
                    (x+panel_w-5, panel_y+panel_h-5, -1, -1),
                ):
                    p.drawLine(cx, cy, cx + sx*corner, cy)
                    p.drawLine(cx, cy, cx, cy + sy*corner)
            p.setPen(QPen(QColor(180, 250, 255, 55), 1))
            p.drawLine(x+18, panel_y+2, x+panel_w-18, panel_y+2)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(accent.red(), accent.green(), accent.blue(), 22))
            p.drawEllipse(x+panel_w-76, panel_y+12, 58, 58)
            # Floating luminous emblem, typography hierarchy and live activity rail.
            emblem_x, emblem_y = x+panel_w-48, panel_y+43
            p.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 115), 1))
            p.setBrush(QColor(accent.red(), accent.green(), accent.blue(), 18))
            p.drawEllipse(emblem_x-24, emblem_y-24, 48, 48)
            p.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 205), 1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(emblem_x-17, emblem_y-17, 34, 34)
            p.drawArc(emblem_x-17, emblem_y-17, 34, 34, int(self._pulse*180*16), 235*16)
            p.setPen(QColor(accent.red(), accent.green(), accent.blue(), 235))
            p.setFont(QFont("Consolas", max(9, int(h*.018)), QFont.Weight.Bold))
            p.drawText(x+20, panel_y+37, title)
            p.setPen(QColor("#9ac7d8"))
            p.setFont(QFont("Consolas", max(7, int(h*.010))))
            p.drawText(x+20, panel_y+59, subtitle)
            if i == 3:
                p.setPen(QColor("#8dffc7" if self._security_watch_active else "#f0c987"))
                p.setFont(QFont("Consolas", max(7, int(h*.010)), QFont.Weight.Bold))
                p.drawText(x+20, panel_y+82, self._security_status[:34])
            p.setPen(QColor("#e2fbff"))
            p.setFont(QFont("Consolas", max(8, int(h*.012)), QFont.Weight.Bold))
            p.drawText(x+20, panel_y+panel_h-24, "↗  " + action)
            p.setPen(QColor(accent.red(), accent.green(), accent.blue(), 130))
            p.setFont(QFont("Consolas", max(14, int(h*.026)), QFont.Weight.Bold))
            p.drawText(x+panel_w-52, panel_y+panel_h-18, number)
            rail_y = panel_y+panel_h-9
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(accent.red(), accent.green(), accent.blue(), 32))
            p.drawRoundedRect(x+20, rail_y, max(10, panel_w-40), 2, 1, 1)
            rail_w = max(10, int((panel_w-40) * (.48 + .12 * math.sin(self._pulse+i))))
            p.setBrush(QColor(accent.red(), accent.green(), accent.blue(), 205))
            p.drawRoundedRect(x+20, rail_y, rail_w, 2, 1, 1)
            p.restore()

        # Prefer the residential IP-camera frame from the existing monitor.
        # The gesture webcam remains a clearly separate fallback source.
        feed = self._security_camera_image
        if feed is None or feed.isNull():
            feed = self._camera_image
        if feed is not None and not feed.isNull():
            preview_w = min(340, max(220, int(w*.27)))
            preview_h = min(230, max(150, int(h*.25)))
            target = feed.scaled(preview_w, preview_h, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            ix, iy = w-target.width()-42, 82
            p.setPen(QPen(QColor(78, 224, 250, 220), 1.4))
            p.setBrush(QColor(2, 15, 29, 242))
            thumb_items = self._security_thumbnails[:4] if self._security_camera_image is not None else []
            thumb_height = 58 if thumb_items else 0
            p.drawRoundedRect(ix-9, iy-9, target.width()+18, target.height()+43+thumb_height, 13, 13)
            p.setPen(QPen(QColor(78, 224, 250, 70), 1))
            p.drawLine(ix, iy-3, ix+target.width(), iy-3)
            p.drawImage(ix, iy, target)
            p.setPen(QColor("#8befff"))
            p.setFont(QFont("Consolas", 8, QFont.Weight.Bold))
            if self._security_camera_image is not None:
                label = f"HOME SECURITY · CAM {self._security_camera_index+1:02d}/{max(1, self._security_online_count):02d} · ←/→"
            else:
                label = "GESTURE CAMERA · LOCAL"
            p.drawText(ix, iy+target.height()+22, label)
            if thumb_items:
                thumb_gap = 7
                thumb_w = max(42, int((target.width() - thumb_gap*3) / 4))
                thumb_y = iy + target.height() + 34
                for thumb_index, item in enumerate(thumb_items):
                    thumb_name, thumb_image, selected = item
                    if thumb_image is None or thumb_image.isNull():
                        continue
                    thumb_x = ix + thumb_index*(thumb_w+thumb_gap)
                    thumb = thumb_image.scaled(
                        thumb_w, 38, Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                    p.setPen(QPen(
                        QColor(91, 239, 255, 230 if selected else 75),
                        1.5 if selected else 1,
                    ))
                    p.setBrush(QColor(3, 18, 31, 235))
                    p.drawRoundedRect(thumb_x-2, thumb_y-2, thumb_w+4, 50, 5, 5)
                    p.drawImage(thumb_x, thumb_y, thumb)
                    p.setPen(QColor("#a9f7ff" if selected else "#6b9aa9"))
                    p.setFont(QFont("Consolas", 7, QFont.Weight.Bold))
                    p.drawText(thumb_x, thumb_y+47, str(thumb_name)[:10].upper())

        alert = self._security_event_alert
        if alert is not None and time.monotonic() < self._security_event_until:
            title, camera, level = alert
            color = {"CRÍTICO": QColor(255, 88, 112), "ATENÇÃO": QColor(255, 190, 84),
                     "AVISO": QColor(255, 164, 92), "INFO": QColor(93, 222, 255)}.get(level, QColor(93, 222, 255))
            bx, by, bw = 28, h-118, min(390, max(270, int(w*.30)))
            alpha = 185 + int(45 * (0.5 + 0.5 * math.sin(self._pulse*2.8)))
            p.setPen(QPen(QColor(color.red(), color.green(), color.blue(), alpha), 1.5))
            p.setBrush(QColor(3, 13, 27, 232))
            p.drawRoundedRect(bx, by, bw, 76, 12, 12)
            p.setPen(QColor(color.red(), color.green(), color.blue(), 90))
            p.drawLine(bx+13, by+13, bx+13, by+63)
            p.setPen(color)
            p.setFont(QFont("Consolas", 9, QFont.Weight.Bold))
            p.drawText(bx+27, by+27, "◈ SECURITY EVENT / " + level)
            p.setPen(QColor("#e4faff"))
            p.setFont(QFont("Consolas", 11, QFont.Weight.Bold))
            p.drawText(bx+27, by+48, title)
            p.setPen(QColor("#91b8c7"))
            p.setFont(QFont("Consolas", 8))
            p.drawText(bx+27, by+65, camera)

        # Hand cursor with a soft halo and crosshair.
        if self._worker is not None and not self._paused:
            px, py = int(self._cursor[0]*w), int(self._cursor[1]*h)
            p.setBrush(QColor(0, 210, 255, 24))
            p.setPen(QPen(QColor(130, 247, 255, 205), 1.5))
            p.drawEllipse(px-24, py-24, 48, 48)
            p.setPen(QPen(QColor(130, 247, 255, 120), 1))
            p.drawLine(px-34, py, px+34, py)
            p.drawLine(px, py-34, px, py+34)
            p.setBrush(QColor("#d9ffff"))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(px-3, py-3, 6, 6)

        # Footer instrumentation and animated scan line.
        scan_y = int(56 + ((self._pulse*24) % max(1, int(h*.54))))
        p.setPen(QPen(QColor(47, 209, 245, 25), 1))
        p.drawLine(20, scan_y, w-20, scan_y)
        p.setPen(QColor("#477f95"))
        p.setFont(QFont("Consolas", max(7, int(h*.010))))
        p.drawText(24, h-12, "MARK LVI  •  LOCAL RENDER  •  " + ("VISION TRACKING" if self._worker else "READY FOR COMMAND"))
        p.drawText(w-190, h-12, "ESC  /  EXIT ULTRA")
        p.end()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            return
        if event.key() in (Qt.Key.Key_Right, Qt.Key.Key_Left):
            if self._security_online_count > 1:
                step = 1 if event.key() == Qt.Key.Key_Right else -1
                self._security_camera_index = (
                    self._security_camera_index + step
                ) % self._security_online_count
                self._refresh_security_status()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event):
        write_ultra_diagnostic("UltraHudOverlay.closeEvent entered")
        security_timer = getattr(self, "_security_timer", None)
        if security_timer is not None:
            security_timer.stop()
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
