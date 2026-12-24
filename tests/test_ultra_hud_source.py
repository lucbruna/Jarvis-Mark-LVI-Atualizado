"""Static regression checks for the optional JARVIS Ultra HUD."""
import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "core" / "ultra_hud.py"
UI = ROOT / "ui.py"


def _tree(path):
    return ast.parse(path.read_text(encoding="utf-8"))


def test_ultra_hud_module_parses_and_exposes_expected_components():
    tree = _tree(MODULE)
    classes = {node.name: node for node in tree.body if isinstance(node, ast.ClassDef)}
    assert {"_HandWorker", "UltraHudOverlay"} <= set(classes)
    worker_methods = {n.name for n in classes["_HandWorker"].body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    overlay_methods = {n.name for n in classes["UltraHudOverlay"].body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    assert {"run", "stop"} <= worker_methods
    assert {"toggle_vision", "_on_hand", "_activate_at", "_send_command", "closeEvent"} <= overlay_methods


def test_canvas_uses_a_real_qt_paint_event_override():
    tree = _tree(MODULE)
    classes = {node.name: node for node in tree.body if isinstance(node, ast.ClassDef)}
    assert "_HudCanvas" in classes
    methods = {n.name for n in classes["_HudCanvas"].body if isinstance(n, ast.FunctionDef)}
    assert {"__init__", "paintEvent"} <= methods
    source = MODULE.read_text(encoding="utf-8")
    assert "self._on_canvas_hover" in source
    assert "self._on_canvas_click" in source
    assert "self._canvas.paintEvent = self._paint_canvas" not in source


def test_overlay_is_owned_by_the_main_window():
    source = UI.read_text(encoding="utf-8")
    start = source.index("self._ultra_hud = UltraHudOverlay(")
    end = source.index("self._ultra_hud.showFullScreen()", start)
    assert "parent=self" in source[start:end]


def test_destroyed_overlay_reference_is_cleared_before_next_toggle():
    source = UI.read_text(encoding="utf-8")
    assert "self._ultra_hud.destroyed.connect(self._on_ultra_hud_destroyed)" in source
    assert "def _on_ultra_hud_destroyed(self, *_args)" in source
    assert "self._ultra_hud = None" in source


def test_overlay_close_keeps_parent_window_alive():
    # Exercise real Qt window ownership without starting the optional webcam worker.
    from PyQt6.QtWidgets import QApplication, QMainWindow
    from core.ultra_hud import UltraHudOverlay

    app = QApplication.instance() or QApplication([])
    parent = QMainWindow()
    overlay = None
    try:
        parent.show()
        overlay = UltraHudOverlay(parent=parent)
        overlay.show()
        app.processEvents()
        assert parent.isVisible()
        assert overlay.isVisible()

        overlay.close()
        app.processEvents()
        assert parent.isVisible()
        assert not app.closingDown()
    finally:
        if overlay is not None:
            try:
                overlay.close()
            except RuntimeError:
                pass
        parent.close()
        app.processEvents()


def test_hand_tracking_uses_worker_signals_and_explicit_camera_start():
    tree = _tree(MODULE)
    source = MODULE.read_text(encoding="utf-8")
    assert "frame_ready = pyqtSignal(QImage)" in source
    assert "hand_update = pyqtSignal(str, float, float)" in source
    assert "cv2.VideoCapture" in source
    assert "self._worker.start()" in source
    assert "self._worker.stop()" in source


def test_ui_exposes_ultra_hud_without_replacing_existing_assistant():
    source = UI.read_text(encoding="utf-8")
    assert "Ctrl+Shift+J" in source
    assert "UltraHudOverlay" in source
    assert "self.on_text_command" in source
    assert "self._ultra_btn.clicked.connect(self._toggle_ultra_hud)" in source


def test_gesture_layer_does_not_add_unrestricted_shell_execution():
    tree = _tree(MODULE)
    forbidden = {"system", "popen", "run", "call", "check_output", "eval", "exec"}
    calls = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = node.func.attr if isinstance(node.func, ast.Attribute) else (
                node.func.id if isinstance(node.func, ast.Name) else ""
            )
            if name in forbidden:
                calls.append(name)
    assert not calls

def test_camera_worker_stop_reports_timeout_instead_of_discarding_thread():
    source = MODULE.read_text(encoding="utf-8")
    assert "def stop(self, timeout_ms: int = 2500) -> bool:" in source
    assert "return self.wait(max(0, int(timeout_ms)))" in source


def test_overlay_defers_close_when_camera_worker_is_still_running():
    source = MODULE.read_text(encoding="utf-8")
    close_start = source.rindex("    def closeEvent(self, event):")
    close_body = source[close_start:]
    assert "if not worker.stop():" in close_body
    assert "worker.finished.connect(self.close)" in close_body
    assert "if not worker.isRunning():" in close_body
    assert "QTimer.singleShot(0, self.close)" in close_body
    assert "event.ignore()" in close_body
    assert close_body.index("event.ignore()") < close_body.index("self._timer.stop()")


def test_vision_toggle_keeps_worker_reference_when_stop_times_out():
    source = MODULE.read_text(encoding="utf-8")
    toggle_start = source.index("    def toggle_vision(self):")
    toggle_end = source.index("    def _worker_finished", toggle_start)
    toggle_body = source[toggle_start:toggle_end]
    timeout_branch = toggle_body[toggle_body.index("if not self._worker.stop():"):toggle_body.index("self._worker = None")]
    assert "return" in timeout_branch
    assert "STOPPING CAMERA" in timeout_branch


def test_main_window_waits_for_ultra_hud_destruction_before_closing():
    source = UI.read_text(encoding="utf-8")
    assert "self._closing_after_ultra = False" in source
    assert "if self._closing_after_ultra:" in source
    assert "QTimer.singleShot(0, self.close)" in source
    start = source.index("    def closeEvent(self, event) -> None:", source.index("class MainWindow"))
    end = source.index("    def _toggle_ultra_hud", start)
    close_body = source[start:end]
    assert "overlay.close()" in close_body
    assert "event.ignore()" in close_body
    assert "super().closeEvent(event)" in close_body


def test_toggle_does_not_drop_overlay_when_camera_close_is_deferred():
    source = UI.read_text(encoding="utf-8")
    start = source.index("    def _toggle_ultra_hud", source.index("class MainWindow"))
    end = source.index("    def _show_camera_frame", start)
    body = source[start:end]
    close_branch = body[body.index("if self._ultra_hud is not None and self._ultra_hud.isVisible():"):body.index("from core.ultra_hud import UltraHudOverlay")]
    assert "self._ultra_hud.close()" in close_branch
    assert "self._ultra_hud = None" not in close_branch
    assert "destroyed.connect(self._on_ultra_hud_destroyed)" in body


def test_canvas_contains_render_exceptions_instead_of_propagating_to_qt():
    source = MODULE.read_text(encoding="utf-8")
    start = source.index("    def paintEvent(self, event):")
    end = source.index("\n\n\nclass _HandWorker", start)
    body = source[start:end]
    assert "try:" in body
    assert "except Exception as exc:" in body
    assert "ULTRA HUD RENDER ERROR" in body
    assert "self._paint_callback(event)" in body


def test_cinematic_hud_limits_software_render_rate():
    source = MODULE.read_text(encoding="utf-8")
    assert "self._timer.start(66)" in source
    assert "if not self.isVisible() or self.isMinimized():" in source
    animate_start = source.index("    def _animate(self):")
    animate_end = source.index("    def _paint_canvas", animate_start)
    animate_body = source[animate_start:animate_end]
    assert animate_body.index("if not self.isVisible()") < animate_body.index("self._canvas.update()")


def test_ultra_hud_persists_launch_and_crash_diagnostics_outside_install_dir():
    source = MODULE.read_text(encoding="utf-8")
    assert "LOCALAPPDATA" in source
    assert '"logs"' in source
    assert '"ultra_diagnostics.log"' in source
    assert "faulthandler.enable" in source
    assert "UNHANDLED THREAD EXCEPTION" in source
    assert "os.fsync(_DIAG_HANDLE.fileno())" in source
    ui_source = UI.read_text(encoding="utf-8")
    assert "ULTRA button clicked; beginning overlay creation" in ui_source
    assert "showFullScreen returned successfully" in ui_source


def test_ultra_cards_open_real_modules_on_mouse_click():
    source = MODULE.read_text(encoding="utf-8")
    tree = _tree(MODULE)
    classes = {node.name: node for node in tree.body if isinstance(node, ast.ClassDef)}
    canvas_methods = {n.name for n in classes["_HudCanvas"].body if isinstance(n, ast.FunctionDef)}
    overlay_methods = {n.name for n in classes["UltraHudOverlay"].body if isinstance(n, ast.FunctionDef)}
    assert "mousePressEvent" in canvas_methods
    assert {"_on_canvas_click", "_open_module"} <= overlay_methods
    assert all(name in source for name in ("_SystemStatusDialog", "_NeuralReactorDialog", "_BrowserDialog"))
    assert 'self._open_module("system")' in source or 'self._open_module(module)' in source
    assert "QDesktopServices.openUrl" in source


def test_system_status_uses_live_host_telemetry_without_blocking_cpu_sampling():
    source = MODULE.read_text(encoding="utf-8")
    assert "psutil.cpu_percent(interval=None)" in source
    assert "psutil.virtual_memory()" in source
    assert "psutil.net_io_counters()" in source
    assert "pynvml.nvmlDeviceGetUtilizationRates" in source
    assert "self._timer.start(1500)" in source


def test_neural_reactor_reports_observable_host_state_and_can_send_commands():
    source = MODULE.read_text(encoding="utf-8")
    assert "class _NeuralReactorDialog" in source
    assert "self.command_callback(command)" in source
    assert "CPU {cpu:.0f}%" in source
    assert "Assistant bridge:" in source


def test_browser_panel_has_embedded_engine_or_safe_default_browser_fallback():
    source = MODULE.read_text(encoding="utf-8")
    assert "class _BrowserDialog" in source
    assert "QWebEngineView" in source
    assert "QDesktopServices.openUrl(url)" in source
    assert "Windows could not open the default browser" in source


def test_ultra_hud_uses_layered_holographic_3d_visual_language():
    source = MODULE.read_text(encoding="utf-8")
    assert "QLinearGradient" in source
    assert "Perspective floor grid" in source
    assert "Floating concentric rings" in source
    assert "Main spherical shell" in source
    assert "Glassmorphism information panels" in source
    assert "self._tile_rects" in source


def test_ultra_hud_has_animated_depth_layers_and_extruded_glass_cards():
    source = MODULE.read_text(encoding="utf-8")
    assert "grid_phase = (self._pulse * 13.0)" in source
    assert "Moving data particles" in source
    assert "Fine energy meridians" in source
    assert "Bright specular sweep" in source
    assert "Multi-layer extrusion" in source
    assert "Floating luminous emblem" in source
    assert "live activity rail" in source

def test_ultra_hud_has_cinematic_targeting_reticle_and_honest_telemetry_labels():
    source = MODULE.read_text(encoding="utf-8")
    assert "Cinematic targeting reticle" in source
    assert "reticle_r = radius * 1.72" in source
    assert '"CORE / FIELD"' in source
    assert '"LINK / ACTIVE"' in source


def test_ultra_cards_have_pointer_hover_feedback_and_leave_reset():
    source = MODULE.read_text(encoding="utf-8")
    canvas_start = source.index("class _HudCanvas")
    canvas_end = source.index("\n\n\nclass _HandWorker", canvas_start)
    canvas = source[canvas_start:canvas_end]
    assert "self.setMouseTracking(True)" in canvas
    assert "def mouseMoveEvent(self, event):" in canvas
    assert "def leaveEvent(self, event):" in canvas
    overlay_start = source.index("class UltraHudOverlay")
    overlay = source[overlay_start:]
    assert "def _on_canvas_hover(self, point):" in overlay
    assert "self._hover_tile = hovered" in overlay
    assert "if getattr(self, \"_hover_tile\", -1) == i:" in overlay
    assert "QRadialGradient(x + panel_w*.5, panel_y + panel_h*.5, panel_w*.78)" in overlay



def test_reactor_energy_responds_to_observable_ui_events_and_eases_to_idle():
    source = MODULE.read_text(encoding="utf-8")
    overlay_start = source.index("class UltraHudOverlay")
    overlay = source[overlay_start:]
    assert 'self._activity_mode = "IDLE"' in overlay
    assert "def _set_activity(self, mode: str, level: float = 0.35):" in overlay
    assert 'self._set_activity("GESTURE"' in overlay
    assert 'self._set_activity("TRANSMIT", 1.0)' in overlay
    assert "self._activity_level += (self._activity_target - self._activity_level) * 0.16" in overlay
    assert "energy = max(0.0, min(1.0, getattr(self, \"_activity_level\", 0.0)))" in overlay
    assert "start_angle = int((self._pulse*(230 + energy*115) + idx*91) * 16)" in overlay


def test_reactor_activity_labels_do_not_claim_microphone_or_model_internal_data():
    source = MODULE.read_text(encoding="utf-8")
    overlay_start = source.index("class UltraHudOverlay")
    overlay = source[overlay_start:]
    assert "observable UI events" in overlay
    assert "not presented as microphone amplitude or model thoughts" in overlay



def test_ultra_reactor_tracks_real_assistant_pcm_voice_activity():
    hud = MODULE.read_text(encoding="utf-8")
    ui = UI.read_text(encoding="utf-8")
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "def set_voice_activity(self, state: str, level: float = 0.0):" in hud
    assert 'self._set_activity("VOICE", 0.22 + 0.78 * level' in hud
    assert "_ultra_voice_sig = pyqtSignal(str, float)" in ui
    assert "self._ultra_voice_sig.connect(self._apply_ultra_voice_state)" in ui
    assert "overlay.set_voice_activity(state, level)" in ui
    assert "def set_ultra_voice_state(self, state: str, level: float = 0.0):" in ui
    assert 'self.ui.set_ultra_voice_state("SPEAKING", self._out_level)' in main
    assert 'self.ui.set_ultra_voice_state("SPEAKING", lvl)' in main
    assert 'self.ui.set_ultra_voice_state("LISTENING", 0.0)' in main
    assert "self.ui.push_ultra_visemes(frames, hop, at)" in main
    assert "_ultra_viseme_sig = pyqtSignal(object, float, float)" in ui
    assert "overlay.set_viseme_schedule(frames, hop, at)" in ui
    assert "def set_viseme_schedule(self, frames, hop: float, at: float):" in hud
    assert "index = int((time.time() - start) / hop)" in hud
    assert "voice_level, mouth_open, mouth_width = self._viseme_shape" in hud


def test_ultra_command_transmission_reports_missing_or_failed_bridge():
    source = MODULE.read_text(encoding="utf-8")
    start = source.index("    def _dispatch(self, command) -> bool:")
    end = source.index("    def _animate(self):", start)
    body = source[start:end]
    assert 'self._on_status("COMMAND BRIDGE UNAVAILABLE")' in body
    assert "return False" in body
    assert "self.command_callback(command)" in body
    assert "return True" in body
    assert 'self._status = "COMMAND SUBMITTED TO ASSISTANT"' in body
    assert '"COMMAND TRANSMITTED"' not in body


def test_viseme_schedule_bounds_frames_and_rejects_non_finite_values():
    source = MODULE.read_text(encoding="utf-8")
    start = source.index("    def set_viseme_schedule(")
    end = source.index("    def _on_status(", start)
    body = source[start:end]
    assert "if index >= 1500:" in body
    assert "math.isfinite(v)" in body
    assert "math.isfinite(start)" in body
    assert "self._viseme_schedule = None" in body


def test_ultra_status_chip_reflects_live_interaction_modes():
    source = MODULE.read_text(encoding="utf-8")
    assert '"VOICE": ("VOICE OUTPUT"' in source
    assert '"LISTEN": ("LISTENING"' in source
    assert '"TRANSMIT": ("COMMAND LINK"' in source
    assert '"GESTURE": ("GESTURE CONTROL"' in source
    assert '"ATTENTION": ("SYSTEM ATTENTION"' in source


def test_ultra_uses_existing_holographic_face_avatar_with_safe_fallback():
    source = MODULE.read_text(encoding="utf-8")
    assert "from core.avatar import HoloAvatar" in source
    assert "self._avatar = HoloAvatar()" in source
    assert "ULTRA face avatar unavailable; reactor fallback retained" in source
    assert "self._avatar.paint(" in source
    assert 'if voice_level > 0.015 and self._avatar is None:' in source
    assert "v_seq=v_seq, v_hop=v_hop" in source


def test_nuitka_packages_canonical_face_mesh_asset():
    build = (ROOT / "scripts" / "build_nuitka.py").read_text(encoding="utf-8")
    assert "--include-data-file=core/face_model.obj=core/face_model.obj" in build


def test_phonetic_aperture_is_only_drawn_when_face_avatar_is_unavailable():
    source = MODULE.read_text(encoding="utf-8")
    marker = "# Phonetic aperture follows the scheduled PCM visemes"
    start = source.index(marker)
    end = source.index("# Reactor labels", start)
    block = source[start:end]
    assert "if voice_level > 0.015 and self._avatar is None:" in block


def test_ultra_idle_avatar_keeps_eyes_open_and_alert():
    source = MODULE.read_text(encoding="utf-8")
    assert '"IDLE": "IDLE"' in source
    assert '"TRANSMIT": "THINKING"' in source
    assert '"LISTEN": "LISTENING"' in source



def test_avatar_drains_final_viseme_frames_before_schedule_is_cleared():
    source = MODULE.read_text(encoding="utf-8")
    start = source.index("    def _animate(self):")
    end = source.index("    def _paint_canvas(self, event):", start)
    body = source[start:end]
    assert "schedule_finished = False" in body
    assert "schedule_finished = True" in body
    assert "self._avatar.step(" in body
    assert body.index("self._avatar.step(") < body.index("if schedule_finished:")
    assert "self._viseme_schedule = None" in body
    assert "self._avatar_last_index = -1" in body



def test_camera_worker_releases_capture_for_every_exit_path():
    source = MODULE.read_text(encoding="utf-8")
    start = source.index("    def run(self):", source.index("class _HandWorker"))
    end = source.index("\n\n\nclass _SystemStatusDialog", start)
    body = source[start:end]
    assert "cap = None" in body
    assert "finally:" in body
    assert "if cap is not None:" in body
    assert "cap.release()" in body
    assert "Unhandled camera/vision worker failure" in body


def test_camera_worker_does_not_overwrite_failure_status_with_standby():
    source = MODULE.read_text(encoding="utf-8")
    start = source.index("    def run(self):", source.index("class _HandWorker"))
    end = source.index("\n\n\nclass _SystemStatusDialog", start)
    body = source[start:end]
    assert "terminal_status_sent = False" in body
    assert 'self.status.emit("CAMERA UNAVAILABLE · check Windows camera permission")' in body
    assert 'self.status.emit(f"VISION ERROR · {type(exc).__name__}: {exc}")' in body
    assert "if not terminal_status_sent:" in body
    assert body.index("terminal_status_sent = True", body.index("CAMERA UNAVAILABLE")) < body.index("finally:")
    assert body.index("terminal_status_sent = True", body.index("VISION ERROR")) < body.index("finally:")



def test_ultra_home_security_tile_routes_mouse_and_gesture_to_main_camera_panel():
    hud = MODULE.read_text(encoding="utf-8")
    ui = UI.read_text(encoding="utf-8")
    tree = ast.parse(hud)
    classes = {node.name: node for node in tree.body if isinstance(node, ast.ClassDef)}
    ultra_init = next(node for node in classes["UltraHudOverlay"].body if isinstance(node, ast.FunctionDef) and node.name == "__init__")
    reactor_init = next(node for node in classes["_NeuralReactorDialog"].body if isinstance(node, ast.FunctionDef) and node.name == "__init__")
    assert "security_callback" in {arg.arg for arg in ultra_init.args.args}
    assert "security_callback" not in {arg.arg for arg in reactor_init.args.args}
    assert 'elif module == "security":' in hud
    assert "callback = self.security_callback" in hud
    assert "QTimer.singleShot(0, callback)" in hud
    assert 'modules = ("system", "reactor", "browser", "security")' in hud
    assert '("HOME SECURITY", "RESIDENTIAL  /  CAMERA NETWORK", "OPEN SECURITY CENTRE", "04"' in hud
    assert "panel_w = min(int(w*.215), 310)" in hud
    assert "security_callback=self._open_residential_vision" in ui


def test_ultra_home_security_tile_displays_live_camera_telemetry_without_paint_io():
    hud = MODULE.read_text(encoding="utf-8")
    ui = UI.read_text(encoding="utf-8")
    assert "security_status_callback=None" in hud
    assert "self._security_timer.setInterval(2500)" in hud
    assert "self._security_timer.timeout.connect(self._refresh_security_status)" in hud
    refresh_start = hud.index("    def _refresh_security_status(self):")
    refresh_end = hud.index("    def _open_module(", refresh_start)
    refresh_body = hud[refresh_start:refresh_end]
    assert "self.security_status_callback()" in refresh_body
    assert "ONLINE" in refresh_body
    paint_start = hud.index("    def _paint_canvas(self, event):")
    paint_end = hud.index("    def keyPressEvent", paint_start)
    paint_body = hud[paint_start:paint_end]
    assert "self._security_status" in paint_body
    assert "security_status_callback()" not in paint_body
    assert "security_status_callback=self._security_status_snapshot" in ui
    assert 'return {"total": len(cameras), "online": online, "watching": monitor.running}' in ui



def test_ultra_prefers_residential_monitor_frame_and_keeps_gesture_feed_distinct():
    hud = MODULE.read_text(encoding="utf-8")
    ui = UI.read_text(encoding="utf-8")
    assert "security_frame_callback=None" in hud
    assert "self.security_frame_callback(self._security_camera_index)" in hud
    assert "self._security_camera_image = image" in hud
    assert "preview_w = min(340, max(220, int(w*.27)))" in hud
    assert "preview_h = min(230, max(150, int(h*.25)))" in hud
    assert "QColor(2, 15, 29, 242)" in hud
    assert 'label = f"HOME SECURITY · CAM {self._security_camera_index+1:02d}/{max(1, self._security_online_count):02d} · ←/→"' in hud
    assert "security_frame_callback=self._security_frame_snapshot" in ui
    assert "security_thumbnails_callback=self._security_thumbnail_snapshots" in ui
    assert "security_events_callback=self._security_event_snapshot" in ui
    assert "def _attach_security_event_listener(self)" in ui
    assert "def _queue_security_event(self, event: dict)" in ui
    assert "def _security_event_snapshot(self) -> list[dict]" in ui
    assert "remove_listener(listener)" in ui
    assert "def _security_thumbnail_snapshots(self, selected_index: int = 0)" in ui
    assert "window = online[start:start + 4]" in ui
    assert "camera is online[selected]" in ui
    assert "thumb_name, thumb_image, selected = item" in hud
    assert "self.security_thumbnails_callback(self._security_camera_index)" in "".join(hud.split())
    assert "self.security_events_callback()" in hud
    assert "PESSOA DETECTADA" in hud
    assert "MOVIMENTO DETECTADO" in hud
    assert "SECURITY EVENT" in hud
    assert "thumb_items = self._security_thumbnails[:4]" in hud
    assert "monitor.latest_frame(camera_id)" in ui
    assert "def _security_frame_snapshot(self, selected_index: int = 0)" in ui
    assert "index = int(selected_index) % len(online)" in ui
    assert "cv2.VideoCapture" not in ui[ui.index("    def _security_frame_snapshot"):ui.index("    def _open_residential_vision")]
    hud = (ROOT / "core" / "ultra_hud.py").read_text(encoding="utf-8")
    assert "self._security_camera_index = 0" in hud
    assert "Qt.Key.Key_Right, Qt.Key.Key_Left" in hud
    assert "HOME SECURITY · CAM" in hud


def test_avatar_glances_toward_the_glass_module_that_receives_pointer_focus():
    source = MODULE.read_text(encoding="utf-8")
    start = source.index("    def _set_hover_tile(")
    end = source.index("    def _on_canvas_click", start)
    body = source[start:end]
    assert "self._avatar.glance(0.0, 0.0, hold=0.8)" in body
    assert "self._avatar.glance(dx, dy, hold=1.6)" in body
    assert "canvas_w = max(1, self._canvas.width())" in body
    assert "canvas_h = max(1, self._canvas.height())" in body
    assert "if hovered == self._hover_tile:" in body
    assert "ULTRA avatar module-glance animation failed" in body


def test_hand_tracking_updates_same_hover_focus_as_mouse_and_avatar():
    source = MODULE.read_text(encoding="utf-8")
    hand_start = source.index("    def _on_hand(self, gesture, x, y):")
    hand_end = source.index("    def _activate_at", hand_start)
    hand_body = source[hand_start:hand_end]
    assert "px = float(x) * max(1, self._canvas.width())" in hand_body
    assert "py = float(y) * max(1, self._canvas.height())" in hand_body
    assert "self._set_hover_tile(hovered, hovered_rect)" in hand_body
    focus_start = source.index("    def _set_hover_tile(self, hovered: int, hovered_rect=None):")
    focus_end = source.index("    def _on_canvas_click", focus_start)
    focus_body = source[focus_start:focus_end]
    assert "self._avatar.glance(dx, dy, hold=1.6)" in focus_body
    assert "if hovered == self._hover_tile:" in focus_body
    assert "self._canvas.update()" in focus_body



def test_focused_ultra_module_gets_clipped_scan_beam_and_corner_brackets():
    source = MODULE.read_text(encoding="utf-8")
    paint_start = source.index("    def _paint_canvas(self, event):")
    paint_body = source[paint_start:]
    assert 'if getattr(self, "_hover_tile", -1) == i:' in paint_body
    assert "sweep_x = x + 12 + ((self._pulse * 0.42 + i * 0.19) % 1.0)" in paint_body
    assert "p.setClipRect(x+2, panel_y+2, panel_w-4, panel_h-4)" in paint_body
    assert "p.fillRect(int(sweep_x-15), panel_y+3, 30, panel_h-6, beam)" in paint_body
    assert "p.drawLine(cx, cy, cx + sx*corner, cy)" in paint_body
    assert "p.drawLine(cx, cy, cx, cy + sy*corner)" in paint_body



def test_holographic_avatar_palette_tracks_real_assistant_activity_modes():
    source = MODULE.read_text(encoding="utf-8")
    paint_start = source.index("    def _paint_canvas(self, event):")
    paint_body = source[paint_start:]
    for mode in ("VOICE", "LISTEN", "TRANSMIT", "ATTENTION", "VISION", "GESTURE", "IDLE"):
        assert '"' + mode + '": (QColor(' in paint_body
    assert "activity_primary, activity_accent = activity_palette.get(" in paint_body
    assert "energy_strength = max(0.12, min(1.0, self._activity_level))" in paint_body
    assert "self._avatar.paint(" in paint_body
    assert "activity_primary, activity_accent, QColor(4, 15, 30)" in paint_body
    assert "aura_radius = radius * (0.88 + 0.045 * energy_strength" in paint_body


def test_avatar_has_activity_reactive_twin_orbital_rails_with_independent_motion():
    source = MODULE.read_text(encoding="utf-8")
    assert "Twin orbital rails" in source
    assert '"VOICE": (QColor(85, 238, 255)' in source
    assert '"TRANSMIT": (QColor(166, 116, 255)' in source
    assert '(0, 1.42, -24, 0.31, 1)' in source
    assert '(1, 1.29, 31, 0.47, -1)' in source
    assert 'p.scale(1.0, 0.43 if rail == 0 else 0.34)' in source
    assert 'math.degrees(self._rotation * speed * direction' in source
    assert 'orbit_energy = max(0.0, min(1.0, self._activity_level))' in source


def test_cinematic_module_panels_reveal_in_a_staggered_fade_without_extra_timer():
    hud = MODULE.read_text(encoding="utf-8")
    init = hud[hud.index("class UltraHudOverlay"):]
    assert "self._panel_intro = 0.0" in init
    animate_start = hud.index("    def _animate(self):")
    animate_end = hud.index("    def _paint_canvas(self, event):", animate_start)
    animate = hud[animate_start:animate_end]
    assert "self._panel_intro = min(1.0, self._panel_intro + 0.035)" in animate
    paint_start = hud.index("    def _paint_canvas(self, event):")
    paint = hud[paint_start:]
    assert "reveal = max(0.0, min(1.0, (self._panel_intro - i*0.13) / 0.42))" in paint
    assert "p.setOpacity(reveal)" in paint
    assert "if reveal <= 0.0:" in paint
    assert "p.restore()\n\n        # Prefer the residential IP-camera frame" in paint


def test_central_avatar_gets_larger_portrait_scale_and_activity_tinted_oval_rim():
    source = MODULE.read_text(encoding="utf-8")
    paint_start = source.index("    def _paint_canvas(self, event):")
    paint = source[paint_start:]
    assert "portrait_rx = radius * 0.77" in paint
    assert "portrait_ry = radius * 0.96" in paint
    assert "p.drawArc(int(cx - portrait_rx), int(cy - portrait_ry)" in paint
    assert "activity_accent.red(), activity_accent.green()" in paint
    assert "p, cx, cy, radius * 0.82," in paint
    assert "radius * 0.82" in paint


def test_avatar_eyes_have_layered_iris_halo_rim_and_specular_catchlight():
    avatar = (ROOT / "core" / "avatar.py").read_text(encoding="utf-8")
    assert "rad * 1.85" in avatar
    assert "rad * 1.18" in avatar
    assert "rad * 0.42" in avatar
    assert "Primary catchlight" in avatar
    assert "QColor(230, 255, 255)" in avatar


def test_avatar_has_cinematic_forehead_and_cheek_light_layers():
    avatar = (ROOT / "core" / "avatar.py").read_text(encoding="utf-8")
    assert "Soft key/fill lighting across the forehead and cheek planes" in avatar
    assert "(-0.02, -0.30, 0.30, 0.62)" in avatar
    assert "(-0.29, 0.12, 0.24, 0.48)" in avatar
    assert "(0.29, 0.12, 0.24, 0.48)" in avatar
    assert "QRadialGradient(face_cx + ox * r, face_cy + oy * r, light_r)" in avatar
    assert "p.restore()" in avatar


def test_glass_modules_float_with_hit_rectangles_following_the_same_offset():
    hud = MODULE.read_text(encoding="utf-8")
    assert "float_y = math.sin(self._pulse * 0.72 + i * 1.17) * 2.4" in hud
    assert "self._tile_rects.append((x, int(panel_y + float_y), panel_w, panel_h))" in hud
    assert "p.translate(0.0, float_y)" in hud



def test_reactor_has_four_animated_energy_conduits_linking_glass_modules():
    hud = MODULE.read_text(encoding="utf-8")
    assert "QPainterPath" in hud
    assert "Four animated energy conduits visually connect the central reactor" in hud
    assert "conduit.cubicTo(source_x, source_y+bend" in hud
    assert "progress = (self._pulse * 0.19 + link_index * 0.25) % 1.0" in hud
    assert "node = conduit.pointAtPercent(packet_progress)" in hud
    assert "p.drawPath(conduit)" in hud


def test_energy_conduits_reuse_existing_animation_without_extra_timer():
    hud = MODULE.read_text(encoding="utf-8")
    assert "self._pulse * 0.19" in hud
    assert "QTimer(" not in hud[hud.index("# Four animated energy conduits"):hud.index("self._tile_rects = []", hud.index("# Four animated energy conduits"))]


def test_glass_modules_have_animated_clipped_specular_reflections():
    hud = MODULE.read_text(encoding="utf-8")
    assert "A narrow diagonal specular reflection travels across each glass" in hud
    assert "p.setClipRect(x+2, panel_y+2, panel_w-4, panel_h-4)" in hud
    assert "sheen_x = x - panel_h + ((self._pulse * 0.34 + i * 0.23) % 1.0)" in hud
    assert "QLinearGradient(sheen_x, panel_y, sheen_x + panel_h*.62, panel_y + panel_h)" in hud
    assert "p.fillRect(x+2, panel_y+2, panel_w-4, panel_h-4, sheen)" in hud


def test_energy_conduits_react_to_voice_activity_with_two_light_packets():
    hud = MODULE.read_text(encoding="utf-8")
    start = hud.index("# Four animated energy conduits")
    end = hud.index("self._tile_rects = []", start)
    block = hud[start:end]
    assert 'getattr(self, "_activity_level", 0.0)' in block
    assert "conduit_energy = max(0.0, min(1.0, conduit_energy))" not in block
    assert "underglow_alpha = int(16 + conduit_energy * 18)" in block
    assert "filament_alpha = int(58 + conduit_energy * 48)" in block
    assert "for packet_offset, packet_size in ((0.0, 1.0), (0.17, 0.68)):" in block
    assert "conduit.pointAtPercent(packet_progress)" in block
    assert "QTimer(" not in block


def test_avatar_speaking_mouth_uses_theme_tinted_depth_gradient():
    avatar = (ROOT / "core" / "avatar.py").read_text(encoding="utf-8")
    assert "QColor, QLinearGradient, QPainter" in avatar
    assert "mouth_bounds = inner.boundingRect()" in avatar
    assert "mouth_light = QLinearGradient(" in avatar
    assert "mouth_light.setColorAt(0.48, _blend(bg, accent, 34 + 42 * self._mouth))" in avatar
    assert "p.setBrush(QBrush(mouth_light))" in avatar
    assert "p.drawPolygon(inner)" in avatar


def test_avatar_has_balanced_holographic_temple_rim_lights():
    avatar = (ROOT / "core" / "avatar.py").read_text(encoding="utf-8")
    assert "(-0.43, 0.02, 0.16, 0.30),    # left temple rim" in avatar
    assert "(0.43, 0.02, 0.16, 0.30),     # right temple rim" in avatar
    assert "QRadialGradient(face_cx + ox * r, face_cy + oy * r, light_r)" in avatar
    assert "light.setColorAt(1.0, _c(primary, 0))" in avatar


def test_avatar_iris_catchlights_follow_gaze_with_subtle_secondary_reflection():
    avatar = (ROOT / "core" / "avatar.py").read_text(encoding="utf-8")
    assert "catch_x = gx - rad * (0.30 - self._gaze[0] * 0.035)" in avatar
    assert "catch_y = gy - rad * (0.34 - self._gaze[1] * 0.025)" in avatar
    assert "QColor(190, 245, 255), 72 * face * vis" in avatar
    assert "max(0.5, rad * 0.065)" in avatar


def test_avatar_brow_highlight_tracks_expression_without_new_animation_channel():
    avatar = (ROOT / "core" / "avatar.py").read_text(encoding="utf-8")
    assert "brow_energy = min(1.0, abs(self._brow) * 0.55 + abs(self._brow_bias) * 0.65)" in avatar
    assert "QPen(_c(accent, (24 + 54 * brow_energy) * face)" in avatar
    assert "p.drawPolyline(brow_line)" in avatar
    assert "self._brow += (max(-0.4, min(1.2, brow_t)) - self._brow) * 0.20" in avatar


def test_avatar_eye_socket_glint_shares_iris_activity_and_blink_envelope():
    avatar = (ROOT / "core" / "avatar.py").read_text(encoding="utf-8")
    assert "p.drawArc(br, 25 * 16, 130 * 16)" in avatar
    assert "(16 + 26 * amp) * face * vis" in avatar
    assert "max(0.7, r * 0.006)" in avatar
    assert "gx = br.center().x() + self._gaze[0] * br.width() * 0.16" in avatar


def test_execution_center_collects_processes_and_tasks_off_the_ui_thread():
    source = MODULE.read_text(encoding="utf-8")
    assert "class _ExecutionSnapshotWorker(QThread)" in source
    assert "completed = pyqtSignal(object)" in source
    worker_start = source.index("class _ExecutionSnapshotWorker")
    worker_end = source.index("class _SystemStatusDialog", worker_start)
    worker = source[worker_start:worker_end]
    assert "process_manager._snapshot(with_cpu=False)" in worker
    assert "task_store.summarize_tasks()" in worker
    assert "task_store.list_tasks(limit=20)" in worker
    assert "self.completed.emit(result)" in worker
    dialog_start = source.index("class _SystemStatusDialog")
    dialog_end = source.index("class _NeuralReactorDialog", dialog_start)
    dialog = source[dialog_start:dialog_end]
    assert "self._execution_timer.start(5000)" in dialog
    assert "worker.completed.connect(self._apply_execution_snapshot)" in dialog
    assert "if worker is not None and worker.isRunning():" in dialog
    assert "def _show_execution_center(self):" in dialog
    assert "OPEN EXECUTION CENTER" in dialog
    assert "cmdline" not in dialog.lower()


def test_execution_center_persists_incidents_and_resolves_only_after_success():
    source = MODULE.read_text(encoding="utf-8")
    worker_start = source.index("class _ExecutionSnapshotWorker")
    worker_end = source.index("class _SystemStatusDialog", worker_start)
    worker = source[worker_start:worker_end]
    assert 'record_incident("process_snapshot"' in worker or '"process_snapshot", "unavailable"' in worker
    assert '"task_ledger", "unreadable"' in worker
    assert 'resolve_incident("process_snapshot", "unavailable")' in worker
    assert 'resolve_incident("task_ledger", "unreadable")' in worker
    assert worker.index('result["processes"] =') < worker.index('resolve_incident("process_snapshot"')
    assert worker.index('result["tasks"] =') < worker.index('resolve_incident("task_ledger"')
    assert "summarize_incidents()" in worker
    dialog_start = source.index("class _SystemStatusDialog")
    dialog_end = source.index("class _NeuralReactorDialog", dialog_start)
    dialog = source[dialog_start:dialog_end]
    assert '("incidents", "ACTIVE INCIDENTS")' in dialog
    assert "No process is restarted automatically." in dialog
    # Hardware refresh must not overwrite the process snapshot from the worker.
    assert 'self._values["processes"].setText(str(len(psutil.pids())))' not in dialog


def test_gpu_telemetry_initializes_nvml_once_across_refreshes(monkeypatch):
    import sys
    import threading
    from types import SimpleNamespace

    from core.ultra_hud import _SystemStatusDialog

    calls = []
    fake_nvml = SimpleNamespace(
        nvmlInit=lambda: calls.append("init"),
        nvmlDeviceGetHandleByIndex=lambda index: f"gpu-{index}",
        nvmlDeviceGetName=lambda handle: b"Test GPU",
        nvmlDeviceGetUtilizationRates=lambda handle: SimpleNamespace(gpu=37),
        nvmlDeviceGetMemoryInfo=lambda handle: SimpleNamespace(used=50, total=100),
    )
    monkeypatch.setitem(sys.modules, "pynvml", fake_nvml)
    monkeypatch.setattr(_SystemStatusDialog, "_nvml_lock", threading.Lock())
    monkeypatch.setattr(_SystemStatusDialog, "_nvml_initialized", False)
    monkeypatch.setattr(_SystemStatusDialog, "_nvml_handle", None)
    monkeypatch.setattr(_SystemStatusDialog, "_nvml_module", None)

    first = _SystemStatusDialog._gpu_status()
    second = _SystemStatusDialog._gpu_status()

    assert first == "Test GPU · 37% · VRAM 50%"
    assert second == first
    assert calls == ["init"]


def test_gpu_telemetry_handles_zero_vram_without_division_error(monkeypatch):
    import sys
    import threading
    from types import SimpleNamespace

    from core.ultra_hud import _SystemStatusDialog

    fake_nvml = SimpleNamespace(
        nvmlInit=lambda: None,
        nvmlDeviceGetHandleByIndex=lambda index: f"gpu-{index}",
        nvmlDeviceGetName=lambda handle: "Test GPU",
        nvmlDeviceGetUtilizationRates=lambda handle: SimpleNamespace(gpu=0),
        nvmlDeviceGetMemoryInfo=lambda handle: SimpleNamespace(used=0, total=0),
    )
    monkeypatch.setitem(sys.modules, "pynvml", fake_nvml)
    monkeypatch.setattr(_SystemStatusDialog, "_nvml_lock", threading.Lock())
    monkeypatch.setattr(_SystemStatusDialog, "_nvml_initialized", False)
    monkeypatch.setattr(_SystemStatusDialog, "_nvml_handle", None)
    monkeypatch.setattr(_SystemStatusDialog, "_nvml_module", None)

    assert _SystemStatusDialog._gpu_status() == "Test GPU · 0% · VRAM unavailable"

