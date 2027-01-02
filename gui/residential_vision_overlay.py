"""Current Qt HUD panel for local residential/IP camera management.

The panel deliberately consumes only public camera records for display. Camera
credentials are read only inside short-lived connection/stream workers; they
are never placed in widget text or signal payloads.
"""
from __future__ import annotations

import threading
import time

from PyQt6.QtCore import QObject, QRect, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QFont, QPixmap
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
    QApplication, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from gui.theme import C
from gui.style import hud_font


class ResidentialVisionOverlay(QWidget):
    """Read-safe camera dashboard with bounded background tests/discovery."""

    _test_done = pyqtSignal(str, str)
    _discovery_done = pyqtSignal(str)
    _stream_frame = pyqtSignal(bytes)
    _stream_state = pyqtSignal(str)
    _stream_finished = pyqtSignal(str)
    _ptz_done = pyqtSignal(str)

    _OW = 1100
    _OH = 820

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            ResidentialVisionOverlay {{
                background: rgba(0, 6, 10, 248);
                border: 1px solid {C.BORDER_B};
                border-radius: 2px;
            }}
        """)
        self.setMinimumSize(720, 600)
        self.resize(self._OW, self._OH)
        self._rows = {}
        self._stream_stop = threading.Event()
        self._stream_thread = None
        self._live_stream = None
        self._stream_camera_id = None
        self._pending_camera_id = None
        self._preview_timer = QTimer(self)
        self._preview_timer.setInterval(2000)
        self._preview_timer.timeout.connect(self._tick_preview)
        self._preview_camera_id = None
        self._fullscreen = False
        self._full_window_was = False
        self._last_frame = None
        self._lens_mode = "both"
        self._ptz_lock = threading.RLock()
        self._ptz_controller = None
        self._ptz_thread = None
        self._ptz_camera_id = None
        # PTZ segue a câmera explicitamente selecionada, não o stream antigo
        # enquanto a troca assíncrona de transmissão ainda está terminando.
        self._ptz_target_camera_id = None
        self._ptz_speeds = {"suave": (5, 0.10), "normal": (8, 0.14), "rapido": (22, 0.20)}
        self._test_done.connect(self._on_test_done)
        self._discovery_done.connect(self._on_discovery_done)
        self._stream_frame.connect(self._on_stream_frame)
        self._stream_state.connect(self._on_stream_state)
        self._stream_finished.connect(self._on_stream_finished)
        self._ptz_done.connect(self._on_ptz_done)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(8)

        header = QHBoxLayout()
        title = QLabel("◈  HOME SECURITY  /  VISÃO RESIDENCIAL")
        title.setFont(hud_font(11, QFont.Weight.Bold))
        title.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        header.addWidget(title, 1)
        close = QPushButton("✕")
        close.setFixedSize(30, 28)
        close.clicked.connect(self.hide)
        close.setStyleSheet(
            f"QPushButton {{ color: {C.TEXT_DIM}; background: transparent; "
            f"border: 1px solid {C.BORDER}; }} "
            f"QPushButton:hover {{ color: {C.PRI}; border-color: {C.PRI}; }}"
        )
        header.addWidget(close)
        root.addLayout(header)

        subtitle = QLabel(
            "Câmeras IP / Wi-Fi da rede local. Credenciais não são exibidas."
        )
        subtitle.setFont(hud_font(8))
        subtitle.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        root.addWidget(subtitle)

        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setStyleSheet(f"color: {C.BORDER};")
        root.addWidget(line)

        live_header = QHBoxLayout()
        live_title = QLabel("◉  TRANSMISSÃO AO VIVO")
        live_title.setFont(hud_font(9, QFont.Weight.Bold))
        live_title.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        live_header.addWidget(live_title, 1)
        self._live_status = QLabel("OFFLINE")
        self._live_status.setFont(hud_font(8, QFont.Weight.Bold))
        self._live_status.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        live_header.addWidget(self._live_status)
        self._full_btn = self._action_button("⛶ TELA CHEIA", self.toggle_fullscreen_view)
        self._full_btn.setFixedHeight(28)
        live_header.addWidget(self._full_btn)
        root.addLayout(live_header)

        self._live_view = QLabel("Selecione uma câmera e pressione AO VIVO")
        self._live_view.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._live_view.setMinimumHeight(420)
        self._live_view.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        self._live_view.setStyleSheet(
            f"color: {C.TEXT_DIM}; background: rgba(0, 12, 18, 230); "
            f"border: 1px solid {C.BORDER};"
        )
        root.addWidget(self._live_view, 6)
        live_controls = QHBoxLayout()
        self._live_camera = QComboBox()
        self._live_camera.setMinimumWidth(180)
        self._live_camera.setStyleSheet(
            f"QComboBox {{ color: {C.TEXT}; background: rgba(0, 20, 28, 220); "
            f"border: 1px solid {C.BORDER}; padding: 5px; }}"
        )
        self._live_camera.currentIndexChanged.connect(self._on_live_camera_changed)
        self._live_quality = QComboBox()
        self._live_quality.addItem("ALTA", "0")
        self._live_quality.addItem("SUAVE", "1")
        self._live_quality.setFixedWidth(90)
        self._live_quality.setStyleSheet(
            f"QComboBox {{ color: {C.TEXT}; background: rgba(0, 20, 28, 220); "
            f"border: 1px solid {C.BORDER}; padding: 5px; }}"
        )
        self._live_start_btn = self._action_button("▶ AO VIVO", self.start_live)
        self._live_stop_btn = self._action_button("■ PARAR", self.stop_live)
        self._live_stop_btn.setEnabled(False)
        live_controls.addWidget(self._live_camera, 1)
        live_controls.addWidget(self._live_quality)
        live_controls.addWidget(self._live_start_btn)
        live_controls.addWidget(self._live_stop_btn)
        root.addLayout(live_controls)

        ptz_row = QHBoxLayout()
        ptz_row.setSpacing(5)
        lens_label = QLabel("LENTES:")
        lens_label.setFont(hud_font(8, QFont.Weight.Bold))
        lens_label.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        ptz_row.addWidget(lens_label)
        self._lens_combo = QComboBox()
        self._lens_combo.addItem("JUNTAS (2 lentes)", "both")
        self._lens_combo.addItem("FIXA (superior)", "fixed")
        self._lens_combo.addItem("GIRATÓRIA (inferior)", "ptz")
        self._lens_combo.setFixedHeight(28)
        self._lens_combo.setStyleSheet(
            f"QComboBox {{ color: {C.TEXT}; background: rgba(0, 20, 28, 220); "
            f"border: 1px solid {C.BORDER}; padding: 3px; }}"
        )
        self._lens_combo.currentIndexChanged.connect(self._on_lens_mode_changed)
        ptz_row.addWidget(self._lens_combo)

        ptz_label = QLabel("PTZ:")
        ptz_label.setFont(hud_font(8, QFont.Weight.Bold))
        ptz_label.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        ptz_row.addWidget(ptz_label)
        self._speed_combo = QComboBox()
        self._speed_combo.addItem("SUAVE", "suave")
        self._speed_combo.addItem("NORMAL", "normal")
        self._speed_combo.addItem("RÁPIDO", "rapido")
        self._speed_combo.setFixedHeight(28)
        self._speed_combo.setStyleSheet(
            f"QComboBox {{ color: {C.TEXT}; background: rgba(0, 20, 28, 220); "
            f"border: 1px solid {C.BORDER}; padding: 3px; }}"
        )
        self._speed_combo.currentIndexChanged.connect(self._on_speed_changed)
        ptz_row.addWidget(self._speed_combo)

        self._ptz_buttons = {}
        for label, direction in (
            ("◀ GIRAR", "left"), ("▶ GIRAR", "right"),
            ("▲", "up"), ("▼", "down"),
            ("⊕ ZOOM", "zoom_in"), ("⊖ ZOOM", "zoom_out"),
        ):
            button = self._action_button(label, lambda _=False: None)
            button.clicked.disconnect()
            button.setFixedHeight(28)
            # pressed/released permitem toque curto (passo pequeno) ou giro
            # contínuo enquanto o botão permanecer pressionado.
            button.pressed.connect(lambda d=direction: self._ptz_press(d))
            button.released.connect(self._ptz_release)
            ptz_row.addWidget(button)
            self._ptz_buttons[direction] = button
        stop_btn = self._action_button("■ PARAR", self.stop_ptz)
        stop_btn.setFixedHeight(28)
        stop_btn.setStyleSheet(
            f"QPushButton {{ color: {C.RED}; background: transparent; "
            f"border: 1px solid {C.BORDER}; padding: 4px 8px; }}"
            f"QPushButton:hover {{ color: {C.RED}; border-color: {C.RED}; }}"
            f"QPushButton:disabled {{ color: {C.BORDER}; }}"
        )
        ptz_row.addWidget(stop_btn)
        self._ptz_stop_btn = stop_btn
        ptz_row.addStretch(1)
        root.addLayout(ptz_row)
        self._ptz_row_widgets = [lens_label, self._lens_combo, ptz_label, stop_btn]

        self._summary = QLabel("Carregando câmeras…")
        self._summary.setWordWrap(True)
        self._summary.setFont(hud_font(9, QFont.Weight.Bold))
        self._summary.setStyleSheet(f"color: {C.TEXT}; background: transparent;")
        root.addWidget(self._summary)

        self._camera_area = QWidget()
        self._camera_layout = QVBoxLayout(self._camera_area)
        self._camera_layout.setContentsMargins(0, 0, 0, 0)
        self._camera_layout.setSpacing(6)
        self._camera_scroll = QScrollArea()
        self._camera_scroll.setWidgetResizable(True)
        self._camera_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._camera_scroll.setWidget(self._camera_area)
        self._camera_scroll.setStyleSheet("QScrollArea { background: transparent; }")
        root.addWidget(self._camera_scroll, 1)

        self._message = QLabel("")
        self._message.setWordWrap(True)
        self._message.setMinimumHeight(34)
        self._message.setFont(hud_font(8))
        self._message.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        root.addWidget(self._message)
        self._storage_label = QLabel("")
        self._storage_label.setFont(hud_font(7))
        self._storage_label.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        root.addWidget(self._storage_label)

        actions = QHBoxLayout()
        self._add_btn = self._action_button("+ ADICIONAR", self.add_camera)
        self._refresh_btn = self._action_button("ATUALIZAR", self.refresh)
        self._discover_btn = self._action_button("DESCOBRIR ONVIF", self.discover)
        self._watch_btn = self._action_button("INICIAR VIGILÂNCIA", self.toggle_watch)
        self._rec_btn = self._action_button("INICIAR GRAVADOR RTSP", self.toggle_recorder)
        self._grid_btn = self._action_button("GRADE 2x2", self.open_grid_view)
        self._cleanup_btn = self._action_button("LIMPAR GRAVAÇÕES", self.cleanup_recordings_now)
        self._open_folder_btn = self._action_button("ABRIR PASTA", self.open_recordings_folder)
        for b in (self._add_btn, self._refresh_btn, self._discover_btn, self._watch_btn, self._rec_btn, self._grid_btn, self._cleanup_btn, self._open_folder_btn):
            actions.addWidget(b)
        root.addLayout(actions)

        events_title = QLabel("EVENTOS / GRAVAÇÕES (timeline)")
        events_title.setFont(hud_font(8, QFont.Weight.Bold))
        events_title.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        root.addWidget(events_title)
        from PyQt6.QtWidgets import QListWidget
        filt = QHBoxLayout()
        filt.addWidget(QLabel("Câmera:"))
        self._event_camera_filter = QComboBox()
        self._event_camera_filter.addItem("TODAS", "")
        self._event_camera_filter.setMinimumWidth(160)
        self._event_camera_filter.currentIndexChanged.connect(self.refresh_events)
        filt.addWidget(self._event_camera_filter)
        filt.addWidget(QLabel("Tipo:"))
        self._event_kind_filter = QComboBox()
        self._event_kind_filter.addItem("TODOS", "")
        for k, label in [("motion", "MOVIMENTO"), ("person", "PESSOA"), ("recording", "GRAVAÇÃO"), ("connection_lost", "OFFLINE"), ("connection_restored", "ONLINE")]:
            self._event_kind_filter.addItem(label, k)
        self._event_kind_filter.currentIndexChanged.connect(self.refresh_events)
        filt.addWidget(self._event_kind_filter)
        filt.addStretch(1)
        root.addLayout(filt)
        self._events_list = QListWidget()
        self._events_list.setMaximumHeight(140)
        self._events_list.setStyleSheet(
            f"QListWidget {{ color: {C.TEXT}; background: rgba(0, 12, 18, 220); border: 1px solid {C.BORDER}; }}"
        )
        root.addWidget(self._events_list)
        ev_actions = QHBoxLayout()
        self._ev_refresh_btn = self._action_button("ATUALIZAR EVENTOS", self.refresh_events)
        self._ev_open_clip_btn = self._action_button("ABRIR/PLAY", self.open_selected_clip)
        self._ev_open_snap_btn = self._action_button("ABRIR FOTO", self.open_selected_snapshot)
        self._ev_export_btn = self._action_button("EXPORTAR", self.export_selected_clip)
        self._ev_play_btn = self._action_button("PLAY EMBUTIDO", self.play_selected_embedded)
        self._ev_show_btn = self._action_button("MOSTRAR NA PASTA", self.show_selected_in_folder)
        for b in (self._ev_refresh_btn, self._ev_open_clip_btn, self._ev_open_snap_btn, self._ev_export_btn, self._ev_play_btn, self._ev_show_btn):
            ev_actions.addWidget(b)
        root.addLayout(ev_actions)

        self._fs_hide = [
            subtitle, line, self._message, self._camera_scroll,
            self._live_camera, self._live_start_btn, self._live_stop_btn,
            self._add_btn, self._refresh_btn, self._discover_btn, self._watch_btn,
            self._grid_btn, self._cleanup_btn, self._open_folder_btn,
            self._storage_label,
            events_title, self._events_list, self._event_camera_filter, self._event_kind_filter,
            self._ev_refresh_btn, self._ev_open_clip_btn, self._ev_open_snap_btn, self._ev_export_btn, self._ev_play_btn,
        ]

        self._events_timer = QTimer(self)
        self._events_timer.setInterval(10000)
        self._events_timer.timeout.connect(self._tick_events)
        self._events_timer.start()
        self.refresh()
        self.refresh_events()

    def _action_button(self, label, callback):
        button = QPushButton(label)
        button.setFixedHeight(32)
        button.setFont(hud_font(8, QFont.Weight.Bold))
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setStyleSheet(
            f"QPushButton {{ color: {C.TEXT_DIM}; background: transparent; "
            f"border: 1px solid {C.BORDER}; padding: 4px 8px; }}"
            f"QPushButton:hover {{ color: {C.PRI}; border-color: {C.PRI}; }}"
            f"QPushButton:disabled {{ color: {C.BORDER}; }}"
        )
        button.clicked.connect(callback)
        return button

    def toggle_fullscreen_view(self):
        """Expand the live camera to fill the whole monitor; ESC or the button restores."""
        if self._fullscreen:
            self._exit_fullscreen_view()
            return
        self._fullscreen = True
        win = self.window()
        self._full_window_was = bool(win.isFullScreen()) if win is not None else False
        for widget in self._fs_hide:
            widget.hide()
        self._live_view.setMinimumHeight(0)
        self.layout().setContentsMargins(4, 4, 4, 4)
        self.layout().setSpacing(4)
        self._full_btn.setText("↙ SAIR DA TELA CHEIA")
        if win is not None:
            for name in ("_header", "_dock"):
                bar = getattr(win, name, None)
                if bar is not None:
                    bar.hide()
            screen = QApplication.primaryScreen()
            area = screen.availableGeometry() if screen else None
            self._want = (
                (area.width(), area.height()) if area else (self._OW, self._OH)
            )
            if not win.isFullScreen():
                win.showFullScreen()
            if hasattr(win, "_fit_popup"):
                win._fit_popup(self)
        else:
            self.showFullScreen()
        self._live_view.update()

    def _exit_fullscreen_view(self):
        if not self._fullscreen:
            return
        self._fullscreen = False
        for widget in self._fs_hide:
            widget.show()
        self._live_view.setMinimumHeight(420)
        self.layout().setContentsMargins(20, 16, 20, 16)
        self.layout().setSpacing(8)
        self._full_btn.setText("⛶ TELA CHEIA")
        win = self.window()
        if win is not None:
            for name in ("_header", "_dock"):
                bar = getattr(win, name, None)
                if bar is not None:
                    bar.show()
            if not self._full_window_was and win.isFullScreen():
                win.showNormal()
            self._want = (self._OW, self._OH)
            if hasattr(win, "_fit_popup"):
                win._fit_popup(self)
        self._live_view.update()

    def keyPressEvent(self, event):
        if self._fullscreen and event.key() == Qt.Key.Key_Escape:
            self._exit_fullscreen_view()
            event.accept()
            return
        super().keyPressEvent(event)

    def refresh(self):
        from core import residential_vision as rv

        while self._camera_layout.count():
            item = self._camera_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._rows.clear()

        cameras = rv.public_cameras()
        selected = self._live_camera.currentData()
        self._live_camera.blockSignals(True)
        self._live_camera.clear()
        for camera in cameras:
            self._live_camera.addItem(
                f"{camera.get('name', 'Câmera')} — {camera.get('host', '')}",
                camera.get('id'),
            )
        if selected:
            idx = self._live_camera.findData(selected)
            if idx >= 0:
                self._live_camera.setCurrentIndex(idx)
        self._live_camera.blockSignals(False)
        valid_camera_ids = {
            str(camera.get("id")) for camera in cameras if camera.get("id")
        }
        if (
            self._ptz_target_camera_id
            and self._ptz_target_camera_id not in valid_camera_ids
        ):
            # A câmera foi removida: não deixe o controle PTZ apontar para
            # um identificador antigo nem mantenha os botões habilitados.
            self._ptz_target_camera_id = None
            self.stop_ptz()
        if hasattr(self, '_event_camera_filter'):
            sel = self._event_camera_filter.currentData()
            self._event_camera_filter.blockSignals(True)
            self._event_camera_filter.clear()
            self._event_camera_filter.addItem("TODAS", "")
            for camera in cameras:
                self._event_camera_filter.addItem(camera.get('name', camera.get('id','Câmera')), camera.get('id'))
            idx = self._event_camera_filter.findData(sel)
            if idx >= 0:
                self._event_camera_filter.setCurrentIndex(idx)
            self._event_camera_filter.blockSignals(False)
        monitor = rv.ResidentialMonitor.shared()
        status = monitor.camera_status()
        rec_status = {}
        try:
            from core.residential_recorder import get_recorder_manager
            rec_status = get_recorder_manager().status()
        except Exception:
            rec_status = {}
        rec_running = sum(1 for v in rec_status.values() if v.get('running'))
        self._summary.setText(
            f"{len(cameras)} câmera(s) cadastrada(s)  •  "
            f"Vigilância: {'ATIVA' if monitor.running else 'DESLIGADA'}  •  "
            f"Gravador RTSP: {rec_running}/{len(cameras)} ativo(s)"
        )
        self._watch_btn.setText(
            "DESLIGAR VIGILÂNCIA" if monitor.running else "INICIAR VIGILÂNCIA"
        )
        try:
            from core.residential_recorder import get_recorder_manager
            rst = get_recorder_manager().status()
            rec_running = any(v.get('running') for v in rst.values()) if rst else False
            if hasattr(self, '_rec_btn'):
                self._rec_btn.setText('PARAR GRAVADOR RTSP' if rec_running else 'INICIAR GRAVADOR RTSP')
        except Exception:
            pass
        self._update_ptz_buttons()

        if not cameras:
            empty = QLabel(
                "Nenhuma câmera cadastrada. A configuração existente será "
                "mantida; use o comando de voz para cadastrar uma câmera."
            )
            empty.setWordWrap(True)
            empty.setFont(hud_font(9))
            empty.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
            self._camera_layout.addWidget(empty)
            return

        for cam in cameras:
            row = QFrame()
            row.setStyleSheet(
                f"QFrame {{ background: rgba(0, 20, 28, 150); "
                f"border: 1px solid {C.BORDER}; }}"
            )
            layout = QHBoxLayout(row)
            layout.setContentsMargins(10, 7, 8, 7)
            cid = cam.get('id')
            st = status.get(cid, {}).get('state', 'sem leitura')
            rs = rec_status.get(cid, {})
            rec_txt = 'gravando' if rs.get('running') else 'gravador off'
            if rs.get('error'):
                rec_txt += ' (!)'
            name = QLabel(
                f"{cam.get('name', 'Câmera')}  •  {cam.get('host', 'IP não informado')}\n"
                f"{str(cam.get('kind', 'ip')).upper()}  •  "
                f"{'ATIVA' if cam.get('enabled') else 'PAUSADA'}  •  "
                f"{st}  •  {rec_txt}"
            )
            name.setWordWrap(True)
            name.setFont(hud_font(8))
            name.setStyleSheet(f"color: {C.TEXT}; background: transparent; border: none;")
            layout.addWidget(name, 1)
            test = self._action_button("TESTAR", lambda _=False, cid=cam["id"]: self.test_camera(cid))
            controls = QVBoxLayout()
            live = self._action_button("AO VIVO", lambda _=False, cid=cam["id"]: self.start_live(cid))
            rec = self._action_button("REC ON/OFF", lambda _=False, cid=cam["id"]: self.toggle_camera_recorder(cid))
            edit = self._action_button("EDITAR", lambda _=False, item=dict(cam): self.edit_camera(item))
            remove = self._action_button("REMOVER", lambda _=False, cid=cam["id"]: self.remove_camera(cid))
            controls.addWidget(live)
            controls.addWidget(test)
            controls.addWidget(rec)
            controls.addWidget(edit)
            controls.addWidget(remove)
            layout.addLayout(controls)
            self._rows[cam["id"]] = test
            self._camera_layout.addWidget(row)
        self._camera_layout.addStretch(1)

    def _start_preview_mode(self, camera_id: str):
        self._stop_preview_mode()
        self._preview_camera_id = str(camera_id)
        self._live_camera_id = str(camera_id)
        self._live_start_btn.setEnabled(False)
        self._live_stop_btn.setEnabled(True)
        self._live_status.setText("PREVIEW")
        self._message.setText("Preview via gravador (fonte única, sem 2a sessão RTSP).")
        self._preview_timer.start()
        self._tick_preview()

    def _stop_preview_mode(self):
        if hasattr(self, '_preview_timer'):
            try:
                self._preview_timer.stop()
            except Exception:
                pass
        self._preview_camera_id = None

    def _tick_preview(self):
        from core import residential_vision as rv
        cid = str(getattr(self, '_preview_camera_id', '') or '')
        if not cid:
            return
        safe = re.sub(r'[^a-zA-Z0-9_-]', '_', cid)[:24]
        latest = rv.RECORDINGS_DIR / f"{safe}_latest.jpg"
        try:
            if latest.exists():
                data = latest.read_bytes()
                pix = QPixmap()
                if pix.loadFromData(data):
                    self._live_image = pix
                    self._render_live_image()
                    self._live_status.setText("PREVIEW")
                    return
        except Exception:
            pass
        item = rv.get_latest_frame(cid, max_age_s=5.0)
        if item and item.get('jpeg'):
            pix = QPixmap()
            if pix.loadFromData(bytes(item['jpeg'])):
                self._live_image = pix
                self._render_live_image()
                self._live_status.setText("PREVIEW")

    def start_live(self, camera_id=None):
        """Open one registered LAN camera stream without blocking the Qt UI."""
        from core import residential_vision as rv
        camera_id = camera_id or self._live_camera.currentData()
        if camera_id:
            self._ptz_target_camera_id = str(camera_id)
        # se gravador RTSP está ativo, usa preview por snapshot (fonte única, sem 2ª sessão RTSP)
        try:
            from core.residential_recorder import get_recorder_manager
            st = get_recorder_manager().status().get(str(camera_id), {})
            if st.get('running'):
                self._start_preview_mode(str(camera_id))
                return
        except Exception:
            pass
        # pausa gravador RTSP da câmera para evitar disputa de sessão RTSP
        try:
            from core.residential_recorder import get_recorder_manager
            mgr = get_recorder_manager()
            st = mgr.status().get(str(camera_id or ''), {})
            self._rec_paused_for_live = str(camera_id or '') if st.get('running') else None
            mgr.stop_camera(str(camera_id or ''))
        except Exception:
            self._rec_paused_for_live = None
            pass
        if not camera_id:
            self._message.setText("Cadastre ou selecione uma câmera primeiro.")
            return
        # Best-effort: rebind by ONVIF serial when DHCP changed the camera IP.
        try:
            cam_probe = next((c for c in rv.load_cameras(include_secrets=True)
                              if c["id"] == camera_id), None)
            if cam_probe and str(cam_probe.get("serial") or "").strip():
                rv.resolve_camera_hosts_by_serial()
        except Exception:
            pass
        if self._stream_thread and self._stream_thread.is_alive():
            if self._stream_camera_id == camera_id:
                return
            self._pending_camera_id = camera_id
            self._stream_stop.set()
            self._live_start_btn.setEnabled(False)
            self._live_stop_btn.setEnabled(False)
            self._live_status.setText("TROCANDO CÂMERA…")
            self._live_view.setText("Encerrando a câmera anterior e conectando à próxima…")
            self._message.setText("Alternando transmissão automaticamente.")
            return
        self._stream_stop = threading.Event()
        self._stream_camera_id = camera_id
        self._live_start_btn.setEnabled(False)
        self._live_stop_btn.setEnabled(True)
        self._live_status.setText("CONECTANDO…")
        self._live_view.setText("Conectando à câmera da rede local…")
        stop_event = self._stream_stop

        def work():
            cap = None
            stream = None
            monitor = rv.ResidentialMonitor.shared()
            # A câmera ao vivo precisa da sessão RTSP exclusiva: pausa a
            # vigilância para não derrubar o stream nem travar o decodificador.
            monitor.suspend()
            try:
                cam = next(
                    (item for item in rv.load_cameras(include_secrets=True)
                     if item.get("id") == camera_id), None
                )
                if cam is None:
                    raise RuntimeError("Câmera não encontrada.")
                url = rv.camera_url(cam)
                q = str(self._live_quality.currentData() or "0")
                if "subtype=0" in url and q == "1":
                    url = url.replace("subtype=0", "subtype=1")
                elif "subtype=1" in url and q == "0":
                    url = url.replace("subtype=1", "subtype=0")
                try:
                    from core.residential_live import LiveStream
                except Exception:
                    LiveStream = None
                if LiveStream is not None:
                    stream = LiveStream(
                        url, self._stream_frame.emit,
                        open_timeout_ms=10000, read_timeout_ms=8000,
                        allowed_subnets=cam.get("allowed_subnets"),
                        camera_id=str(cam.get("id") or ""),
                        fps=8.0, max_width=800,
                    )
                    self._live_stream = stream
                    stream.start()
                    deadline = time.monotonic() + 12.0
                    while time.monotonic() < deadline and not stop_event.is_set():
                        if stream.last_error:
                            raise RuntimeError(stream.last_error)
                        if stream.status == "AO VIVO":
                            break
                        time.sleep(0.1)
                    if stop_event.is_set():
                        return
                    if stream.status != "AO VIVO":
                        raise RuntimeError(
                            "A câmera não aceitou a conexão de vídeo. Confira o tipo "
                            "(RTSP na porta 554), o caminho do stream e usuário/senha."
                        )
                    suffix = (" · COM ÁUDIO" if stream.audio_enabled
                              else " · SEM ÁUDIO" if stream.audio_error else "")
                    self._stream_state.emit("AO VIVO" + suffix)
                    last_audio = bool(stream.audio_enabled)
                    while not stop_event.is_set():
                        time.sleep(0.3)
                        now_audio = bool(stream.audio_enabled)
                        if now_audio != last_audio:
                            last_audio = now_audio
                            live_suffix = (
                                " · COM ÁUDIO" if now_audio else " · RECONECTANDO ÁUDIO"
                            )
                            self._stream_state.emit("AO VIVO" + live_suffix)
                else:
                    cap = rv._open_capture(
                        url, open_timeout_ms=10000, read_timeout_ms=8000,
                        allowed_subnets=cam.get("allowed_subnets"),
                    )
                    if not cap.isOpened():
                        raise RuntimeError(
                            "A câmera não aceitou a conexão de vídeo. Confira o tipo "
                            "(RTSP na porta 554), o caminho do stream e usuário/senha."
                        )
                    self._stream_state.emit("AO VIVO · SEM ÁUDIO")
                    import cv2
                    last_frame = 0.0
                    while not stop_event.is_set():
                        ok, frame = cap.read()
                        if stop_event.is_set():
                            break
                        if not ok or frame is None:
                            raise RuntimeError("O fluxo parou de enviar imagens.")
                        now = time.monotonic()
                        if now - last_frame < 0.045:
                            continue
                        ok, encoded = cv2.imencode(
                            ".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 78]
                        )
                        if ok:
                            self._stream_frame.emit(encoded.tobytes())
                            last_frame = now
            except Exception as exc:
                self._stream_state.emit("ERRO: " + rv.redact(str(exc)))
            finally:
                if stream is not None:
                    stream.stop()
                self._live_stream = None
                if cap is not None:
                    try:
                        cap.release()
                    except Exception:
                        pass
                monitor.resume()
                self._stream_state.emit("OFFLINE")
                self._stream_finished.emit(camera_id)

        self._stream_thread = threading.Thread(
            target=work, daemon=True, name="JarvisResidentialLiveStream"
        )
        self._stream_thread.start()

    def stop_live(self):
        self._stop_preview_mode()
        try:
            from core.residential_recorder import get_recorder_manager
            mgr = get_recorder_manager()
            paused = getattr(self, '_rec_paused_for_live', None)
            if paused:
                mgr.start_camera(str(paused))
            self._rec_paused_for_live = None
        except Exception:
            pass
        self._pending_camera_id = None
        self._stream_stop.set()
        stream = getattr(self, "_live_stream", None)
        if stream is not None:
            try:
                stream.stop()
            except Exception:
                pass
        self._live_stop_btn.setEnabled(False)
        self._live_status.setText("ENCERRANDO…")
        self._live_view.setText("Transmissão encerrada")

    def _on_live_camera_changed(self, _index):
        camera_id = self._live_camera.currentData()
        if not camera_id:
            self._ptz_target_camera_id = None
            self.stop_ptz()
            self._update_ptz_buttons()
            return
        self._ptz_target_camera_id = str(camera_id)
        self._update_ptz_buttons()
        if self._stream_camera_id and camera_id != self._stream_camera_id:
            self.start_live(camera_id)

    def _on_stream_finished(self, camera_id: str):
        if self._stream_camera_id != camera_id:
            return
        self._stream_thread = None
        self._stream_camera_id = None
        pending = self._pending_camera_id
        self._pending_camera_id = None
        if pending:
            self.start_live(pending)
        else:
            self._live_start_btn.setEnabled(True)
            self._live_stop_btn.setEnabled(False)
            self._live_status.setText("OFFLINE")

    def _on_stream_frame(self, data: bytes):
        self._last_frame = data
        pixmap = QPixmap()
        if not pixmap.loadFromData(data):
            return
        # Câmeras duplas iCSee enviam as duas lentes empilhadas em um único
        # quadro (2304x2592 = 2 x 2304x1296). O recorte permite ver cada lente
        # separadamente sem perder o áudio ou a transmissão ao vivo.
        if self._lens_mode != "both" and pixmap.height() > pixmap.width():
            half = pixmap.height() // 2
            area = (QRect(0, 0, pixmap.width(), half) if self._lens_mode == "fixed"
                    else QRect(0, half, pixmap.width(), pixmap.height() - half))
            pixmap = pixmap.copy(area)
        self._live_view.setPixmap(pixmap.scaled(
            self._live_view.size(), Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        ))

    def _on_lens_mode_changed(self, _index):
        self._lens_mode = str(self._lens_combo.currentData() or "both")
        if self._last_frame:
            self._on_stream_frame(self._last_frame)
        labels = {
            "both": "Exibindo as duas lentes juntas.",
            "fixed": "Exibindo somente a lente fixa (superior).",
            "ptz": "Exibindo somente a lente giratória (inferior); use os botões PTZ.",
        }
        self._message.setText(labels.get(self._lens_mode, ""))

    def _update_ptz_buttons(self):
        selected = bool(
            self._ptz_target_camera_id
            or self._live_camera.currentData()
        )
        with self._ptz_lock:
            busy = bool(self._ptz_controller and self._ptz_controller.active)
        for button in self._ptz_buttons.values():
            button.setEnabled(selected)
        self._ptz_stop_btn.setEnabled(selected and busy)

    def _get_ptz_controller(self):
        from core import residential_vision as rv
        from core.residential_ptz import PTZController

        camera_id = (
            self._ptz_target_camera_id
            or self._stream_camera_id
            or self._live_camera.currentData()
        )
        if not camera_id:
            self._message.setText("Selecione uma câmera para usar o controle PTZ.")
            return None
        with self._ptz_lock:
            controller = self._ptz_controller
            if controller is not None and self._ptz_camera_id != camera_id:
                controller.close()
                controller = None
                self._ptz_controller = None
            if controller is None:
                speed = str(self._speed_combo.currentData() or "suave")
                step, _hold = self._ptz_speeds.get(speed, self._ptz_speeds["suave"])
                try:
                    controller = PTZController(
                        camera_id, step=step,
                        on_error=lambda err: self._ptz_done.emit("Falha no PTZ: " + err),
                    )
                except Exception as exc:
                    self._message.setText("Falha no PTZ: " + rv.redact(str(exc)))
                    return None
                self._ptz_controller = controller
                self._ptz_camera_id = camera_id
            return controller

    def _ptz_press(self, direction: str):
        """Inicia giro suave; manter pressionado mantém o movimento contínuo."""
        from core import residential_vision as rv

        controller = self._get_ptz_controller()
        if controller is None:
            return
        try:
            controller.press(direction)
        except Exception as exc:
            self._message.setText("Falha no PTZ: " + rv.redact(str(exc)))
            with self._ptz_lock:
                self._ptz_controller = None
            self._update_ptz_buttons()
            return
        self._update_ptz_buttons()
        self._message.setText("Girando lente… solte o botão ou pressione ■ PARAR.")

    def _ptz_release(self):
        """Envia parada após o intervalo mínimo, garantindo um passo curto."""
        with self._ptz_lock:
            controller = self._ptz_controller
        if controller is None:
            return
        speed = str(self._speed_combo.currentData() or "suave")
        _step, min_hold = self._ptz_speeds.get(speed, self._ptz_speeds["suave"])
        controller.release(min_hold=min_hold)
        self._message.setText("Movimento PTZ concluído (passo suave).")
        QTimer.singleShot(300, self._update_ptz_buttons)

    def _on_speed_changed(self, _index):
        with self._ptz_lock:
            controller = self._ptz_controller
            if controller is not None and controller.active:
                controller.stop()
            if controller is not None:
                controller.close()
            self._ptz_controller = None
            self._ptz_camera_id = None
        self._update_ptz_buttons()

    def run_ptz(self, direction: str):
        """Compatibilidade: executa um toque curto completo (press + release)."""
        self._ptz_press(direction)
        self._ptz_release()

    def stop_ptz(self):
        """Envia parada na mesma sessão do movimento em curso."""
        with self._ptz_lock:
            controller = self._ptz_controller
        if controller is None:
            return
        controller.stop()
        with self._ptz_lock:
            controller.close()
            self._ptz_controller = None
            self._ptz_camera_id = None
        self._message.setText("Movimento PTZ interrompido.")
        self._update_ptz_buttons()

    def _on_ptz_done(self, message: str):
        self._message.setText(message)
        self._update_ptz_buttons()

    def _on_stream_state(self, message: str):
        if message.startswith("ERRO:"):
            self._message.setText(message)
            self._live_status.setText("FALHA")
        elif message.startswith("AO VIVO"):
            self._live_status.setText("AO VIVO")
            if "COM ÁUDIO" in message:
                self._message.setText("Transmissão recebida (imagem + áudio).")
            elif "RECONECTANDO ÁUDIO" in message:
                self._message.setText("Imagem ao vivo; recuperando o áudio da câmera…")
            elif "SEM ÁUDIO" in message:
                self._message.setText(
                    "Transmissão recebida (somente imagem; áudio indisponível nesta câmera)."
                )
            else:
                self._message.setText("Transmissão recebida da câmera.")
        else:
            self._live_status.setText("OFFLINE")
            self._live_start_btn.setEnabled(True)
            self._live_stop_btn.setEnabled(False)

    def _tick_events(self):
        try:
            if self.isVisible():
                self.refresh_events()
        except Exception:
            pass

    def _update_storage_label(self):
        try:
            from core import residential_vision as rv
            root = rv.SNAPSHOT_DIR
            total = 0
            count = 0
            if root.exists():
                for p in root.rglob('*'):
                    if p.is_file() and p.suffix.lower() in ('.jpg','.jpeg','.mp4'):
                        try:
                            total += p.stat().st_size
                            count += 1
                        except Exception:
                            pass
            gb = total / (1024**3)
            self._storage_label.setText(f"Armazenamento: {count} arquivo(s) | {gb:.2f} GB | {root}")
        except Exception:
            pass

    def open_recordings_folder(self):
        import os, subprocess
        from core import residential_vision as rv
        path = str(rv.SNAPSHOT_DIR)
        try:
            os.makedirs(path, exist_ok=True)
            os.startfile(path)
        except Exception:
            try:
                subprocess.Popen(['explorer', path])
            except Exception as e:
                self._message.setText(f'Nao foi possivel abrir a pasta: {e}')

    def refresh_events(self):
        from core import residential_vision as rv
        from PyQt6.QtWidgets import QListWidgetItem
        self._events_list.clear()
        cam_filter = str(self._event_camera_filter.currentData() or "") if hasattr(self, '_event_camera_filter') else ""
        kind_filter = str(self._event_kind_filter.currentData() or "") if hasattr(self, '_event_kind_filter') else ""
        for ev in rv.load_events(limit=80):
            kind = str(ev.get('kind') or '')
            cid = str(ev.get('camera_id') or '')
            if cam_filter and cid != cam_filter:
                continue
            if kind_filter and kind_filter != 'recording' and kind != kind_filter:
                continue
            if kind_filter == 'recording':
                continue
            cam = str(ev.get('camera_name') or ev.get('camera_id') or 'camera')
            when = str(ev.get('time') or '')
            clip = ' [CLIP]' if ev.get('clip_path') else ''
            rec = ' [REC]' if ev.get('recording_path') else ''
            snap = ' [FOTO]' if ev.get('snapshot') else ''
            label = f"{when}  {cam}  {kind}{snap}{clip}{rec}"
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, ev)
            self._events_list.addItem(item)
        if kind_filter in ('', 'recording'):
            for rec in rv.list_recordings(camera_id=cam_filter, limit=60):
                label = f"{rec.get('time','')}  {rec.get('camera_id','')}  {'SEGMENTO' if rec.get('kind')=='segment' else 'CLIPE'}  {rec.get('name','')}"
                item = QListWidgetItem(label)
                item.setData(Qt.ItemDataRole.UserRole, {
                    'kind': rec.get('kind', 'recording'),
                    'camera_id': rec.get('camera_id', ''),
                    'camera_name': rec.get('camera_id', ''),
                    'time': rec.get('time', ''),
                    'clip_path': rec.get('path', ''),
                })
                self._events_list.addItem(item)

        self._update_storage_label()

    def _selected_event(self):
        item = self._events_list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _open_path(self, path: str):
        import os, subprocess
        if not path or not os.path.exists(path):
            self._message.setText('Arquivo não encontrado (ainda gravando ou já removido).')
            return
        try:
            os.startfile(path)
        except Exception:
            try:
                subprocess.Popen(['explorer', '/select,', path])
            except Exception as e:
                self._message.setText(f'Não foi possível abrir: {e}')

    def open_selected_clip(self):
        ev = self._selected_event() or {}
        path = str(ev.get('clip_path') or ev.get('recording_path') or ev.get('snapshot') or '')
        self._open_path(path)

    def open_selected_snapshot(self):
        ev = self._selected_event() or {}
        self._open_path(str(ev.get('snapshot') or ''))

    def export_selected_clip(self):
        import os, shutil, re
        from PyQt6.QtWidgets import QFileDialog
        ev = self._selected_event() or {}
        src = str(ev.get('clip_path') or ev.get('snapshot') or '')
        if not src or not os.path.exists(src):
            self._message.setText('Selecione um evento/gravação com arquivo disponível.')
            return
        base = os.path.basename(src)
        cam = re.sub(r'[^a-zA-Z0-9_-]+', '_', str(ev.get('camera_name') or ev.get('camera_id') or 'camera'))[:24]
        ts = re.sub(r'[^0-9]+', '-', str(ev.get('time') or ''))[:19].strip('-')
        ext = os.path.splitext(base)[1] or '.mp4'
        suggested = f"{cam}_{ts}{ext}" if ts else base
        dst, _ = QFileDialog.getSaveFileName(self, 'Exportar arquivo', suggested, 'Vídeo/Imagem (*.mp4 *.jpg *.jpeg);;Todos (*.*)')
        if not dst:
            return
        try:
            shutil.copy2(src, dst)
            self._message.setText(f'Arquivo exportado: {dst}')
        except Exception as e:
            self._message.setText(f'Falha ao exportar: {e}')

    def show_selected_in_folder(self):
        import os, subprocess
        ev = self._selected_event() or {}
        path = str(ev.get('clip_path') or ev.get('recording_path') or ev.get('snapshot') or '')
        if not path or not os.path.exists(path):
            self._message.setText('Arquivo nao encontrado (ainda gravando ou ja removido).')
            return
        try:
            subprocess.Popen(['explorer', '/select,', os.path.normpath(path)])
        except Exception as e:
            self._message.setText(f'Nao foi possivel mostrar na pasta: {e}')

    def play_selected_embedded(self):
        import os
        ev = self._selected_event() or {}
        path = str(ev.get('clip_path') or ev.get('snapshot') or '')
        if not path or not os.path.exists(path):
            self._message.setText('Selecione um evento/gravação com arquivo disponível.')
            return
        if path.lower().endswith(('.jpg', '.jpeg', '.png')):
            self._open_path(path)
            return
        try:
            from PyQt6.QtMultimedia import QMediaPlayer, QAudioOutput
            from PyQt6.QtMultimediaWidgets import QVideoWidget
            from PyQt6.QtCore import QUrl
        except Exception:
            self._message.setText('Playback embutido indisponível (QtMultimedia). Abrindo no player externo.')
            self._open_path(path)
            return
        dlg = QDialog(self)
        dlg.setWindowTitle(f"Playback - {os.path.basename(path)}")
        dlg.resize(900, 560)
        layout = QVBoxLayout(dlg)
        video = QVideoWidget()
        layout.addWidget(video, 1)
        player = QMediaPlayer(dlg)
        audio = QAudioOutput(dlg)
        player.setAudioOutput(audio)
        player.setVideoOutput(video)
        btns = QHBoxLayout()
        play = QPushButton('Play/Pause')
        close = QPushButton('Fechar')
        btns.addWidget(play)
        btns.addWidget(close)
        btns.addStretch(1)
        layout.addLayout(btns)
        def toggle():
            if player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
                player.pause()
            else:
                player.play()
        play.clicked.connect(toggle)
        close.clicked.connect(dlg.close)
        dlg.destroyed.connect(player.stop)
        player.setSource(QUrl.fromLocalFile(path))
        player.play()
        dlg.exec()

    def cleanup_recordings_now(self):
        from core import residential_vision as rv
        res = rv.cleanup_recordings()
        self._message.setText(f"Limpeza concluída: {res.get('deleted',0)} arquivo(s) removido(s), {int(res.get('freed_bytes',0))//1024//1024} MB liberados.")
        self.refresh_events()

    def open_grid_view(self):
        """Central multi-câmeras com layouts 1/2/4/9 e uso preferencial de frames compartilhados."""
        import re
        import weakref
        from core import residential_vision as rv
        from core.residential_live import LiveStream

        cams = rv.load_cameras(include_secrets=True)
        if not cams:
            self._message.setText("Cadastre ao menos uma câmera para usar a grade.")
            return

        dlg = QDialog(self)
        dlg.setWindowTitle("Central de vigilância — múltiplas câmeras")
        dlg.resize(1360, 900)
        root = QVBoxLayout(dlg)
        toolbar = QHBoxLayout()
        toolbar.addWidget(QLabel("LAYOUT"))
        layout_choice = QComboBox()
        for count, label in ((1, "1 câmera"), (2, "2 câmeras"), (4, "4 câmeras"), (9, "9 câmeras")):
            layout_choice.addItem(label, count)
        layout_choice.setCurrentIndex(2 if len(cams) >= 4 else (1 if len(cams) >= 2 else 0))
        toolbar.addWidget(layout_choice)
        info = QLabel("Frames compartilhados do monitor/gravador; conexões extras limitadas.")
        info.setWordWrap(True)
        info.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        toolbar.addWidget(info, 1)
        root.addLayout(toolbar)

        grid_host = QWidget()
        grid = QGridLayout(grid_host)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(8)
        root.addWidget(grid_host, 1)
        dlg._streams = []
        dlg._sigs = []
        dlg._tiles = []
        dlg._live_started = set()
        dlg._fallback_by_camera = {}
        dlg._fallback_count = 0
        dlg._fallback_count_lock = threading.Lock()
        # WeakSet evita reter objetos de streams encerrados durante sessões longas.
        dlg._fallback_released_streams = weakref.WeakSet()

        def release_fallback_slot(stream):
            """Libera uma vaga uma única vez, mesmo com encerramento concorrente."""
            with dlg._fallback_count_lock:
                if stream in dlg._fallback_released_streams:
                    return
                dlg._fallback_released_streams.add(stream)
                dlg._fallback_count = max(0, dlg._fallback_count - 1)

        class _Sig(QObject):
            frame = pyqtSignal(bytes)

        def render_frame(lbl, data):
            """Renderiza somente se o widget ainda existir durante um fechamento assíncrono."""
            try:
                pix = QPixmap()
                if not pix.loadFromData(bytes(data)):
                    return False
                lbl.setPixmap(pix.scaled(lbl.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                         Qt.TransformationMode.FastTransformation))
                return True
            except RuntimeError:
                # Um worker pode emitir o último frame enquanto a grade é fechada.
                return False

        def stop_stream_async(stream):
            """Stop RTSP off the UI thread and retain the slot until teardown ends."""
            def _stop():
                try:
                    stream.stop()
                except Exception:
                    pass
                finally:
                    release_fallback_slot(stream)

            try:
                threading.Thread(
                    target=_stop,
                    name="JarvisCameraStreamStop",
                    daemon=True,
                ).start()
            except Exception:
                _stop()

        def stop_fallbacks():
            for st in list(dlg._streams):
                stop_stream_async(st)
            dlg._streams.clear()
            dlg._sigs.clear()
            dlg._live_started.clear()
            dlg._fallback_by_camera.clear()

        def select_ptz_camera(camera_id):
            """Seleciona a câmera do painel para os controles PTZ do dashboard."""
            if not camera_id:
                return
            index = self._live_camera.findData(camera_id)
            if index < 0:
                self._message.setText("Câmera não encontrada na lista de controle.")
                return
            # Só troca o alvo depois de confirmar que a câmera está cadastrada
            # no seletor do painel; evita manter um identificador inválido.
            self.stop_ptz()
            self._ptz_target_camera_id = str(camera_id)
            self._update_ptz_buttons()
            if self._live_camera.currentIndex() == index:
                if self._stream_camera_id != camera_id:
                    self.start_live(camera_id)
            else:
                self._live_camera.setCurrentIndex(index)
            self._message.setText(
                "PTZ direcionado para " + str(self._live_camera.currentText()) +
                ". Use os controles de movimento no painel principal."
            )

        def assign_camera(entry, camera_id):
            """Reatribui uma câmera a um quadrante sem duplicar streams."""
            camera_id = str(camera_id or "")
            if camera_id and any(
                other is not entry and other.get("id") == camera_id
                for other in dlg._tiles
            ):
                selector = entry["selector"]
                selector.blockSignals(True)
                selector.setCurrentIndex(selector.findData(entry["id"]))
                selector.blockSignals(False)
                self._message.setText("Essa câmera já está em outro quadrante.")
                return

            old_id = entry.get("id", "")
            if old_id and old_id != camera_id:
                old_stream = dlg._fallback_by_camera.pop(old_id, None)
                if old_stream is not None:
                    stop_stream_async(old_stream)
                    try:
                        dlg._streams.remove(old_stream)
                    except ValueError:
                        pass
                dlg._live_started.discard(old_id)

            camera = next(
                (item for item in cams if str(item.get("id") or "") == camera_id),
                None,
            )
            entry["camera"] = camera
            entry["id"] = camera_id
            entry["name"].setText(
                str(camera.get("name") or camera.get("host") or "Câmera")
                if camera else "Slot disponível — selecione uma câmera"
            )
            entry["status"].setText("AGUARDANDO SINAL" if camera else "SEM CÂMERA")
            entry["view"].setPixmap(QPixmap())
            entry["view"].setText(
                "Conectando..." if camera else "Selecione uma câmera neste quadrante."
            )
            entry["retry_at"] = 0.0
            entry["ptz_button"].setEnabled(bool(camera))

        def rebuild_tiles():
            while grid.count():
                item = grid.takeAt(0)
                widget = item.widget()
                if widget is not None:
                    widget.deleteLater()
            dlg._tiles.clear()
            count = int(layout_choice.currentData() or 4)
            columns = 1 if count == 1 else (2 if count in (2, 4) else 3)
            initial = cams[:count]
            stop_fallbacks()
            for index in range(count):
                cam = initial[index] if index < len(initial) else None
                cid = str(cam.get("id") or "") if cam else ""
                title_text = (
                    str(cam.get("name") or cam.get("host") or "Câmera")
                    if cam else "Slot disponível — selecione uma câmera"
                )
                tile = QFrame()
                tile.setStyleSheet("QFrame { background: #06131a; border: 1px solid #183845; }")
                box = QVBoxLayout(tile)
                box.setContentsMargins(6, 6, 6, 6)
                name = QLabel(title_text)
                name.setFont(hud_font(8, QFont.Weight.Bold))
                name.setStyleSheet(f"color: {C.ACC}; background: transparent; border: none;")
                selector = QComboBox()
                selector.addItem("— Selecionar câmera —", "")
                for available in cams:
                    available_id = str(available.get("id") or "")
                    if available_id:
                        selector.addItem(
                            str(available.get("name") or available.get("host") or "Câmera"),
                            available_id,
                        )
                selector.setCurrentIndex(selector.findData(cid))
                status = QLabel("AGUARDANDO SINAL" if cam else "SEM CÂMERA")
                status.setStyleSheet("color: #7fb3c9; background: transparent; border: none;")
                view = QLabel(
                    "Conectando..." if cam else "Selecione uma câmera neste quadrante."
                )
                view.setAlignment(Qt.AlignmentFlag.AlignCenter)
                view.setMinimumSize(220, 150)
                view.setStyleSheet(
                    "background: #03090d; color: #7fb3c9; border: 1px solid #183845;"
                )
                box.addWidget(name)
                box.addWidget(selector)
                box.addWidget(status)
                box.addWidget(view, 1)
                entry = {
                    "camera": cam, "id": cid, "name": name, "selector": selector,
                    "view": view, "status": status, "retry_at": 0.0,
                }
                dlg._tiles.append(entry)
                selector.currentIndexChanged.connect(
                    lambda _index, target=entry: assign_camera(
                        target, target["selector"].currentData()
                    )
                )
                ptz_button = QPushButton("USAR PTZ DESTA CÂMERA")
                ptz_button.setFixedHeight(26)
                ptz_button.setEnabled(bool(cam))
                ptz_button.setStyleSheet(
                    f"QPushButton {{ color: {C.PRI}; background: #0a202a; "
                    f"border: 1px solid {C.BORDER}; padding: 3px 8px; }}"
                    f"QPushButton:hover {{ border-color: {C.PRI}; }}"
                )
                ptz_button.clicked.connect(
                    lambda _checked=False, target=entry: select_ptz_camera(target["id"])
                )
                entry["ptz_button"] = ptz_button
                box.addWidget(ptz_button)
                grid.addWidget(tile, index // columns, index % columns)

        def start_fallback(entry):
            cam = entry["camera"]
            cid = entry["id"]
            if cid in dlg._live_started:
                return
            if time.monotonic() < float(entry.get("retry_at") or 0.0):
                return
            # Reserva/libera vagas sob o mesmo lock usado pelas rotinas de teardown.
            with dlg._fallback_count_lock:
                slot_available = dlg._fallback_count < 2
                if slot_available:
                    dlg._fallback_count += 1
            # Evita nove sessões RTSP simultâneas: fallback direto fica limitado a duas.
            if not slot_available:
                # Evita tentar iniciar o mesmo fallback a cada ciclo de 1,5 s.
                # A tile volta a tentar quando o atraso expirar e uma vaga liberar.
                entry["retry_at"] = time.monotonic() + 5.0
                entry["status"].setText("AGUARDANDO VAGA RTSP")
                entry["view"].setText(
                    "Limite de duas conexões extras atingido. Nova tentativa em 5 segundos."
                )
                return
            dlg._live_started.add(cid)
            stream = None
            sig = None
            try:
                sig = _Sig()
                dlg._sigs.append(sig)
                sig.frame.connect(lambda data, l=entry["view"]: render_frame(l, data))
                stream = LiveStream(
                    rv.camera_url(cam), sig.frame.emit,
                    open_timeout_ms=8000, read_timeout_ms=8000,
                    allowed_subnets=cam.get("allowed_subnets"),
                    camera_id=cid, audio=False, fps=2.0, max_width=480,
                )
                dlg._streams.append(stream)
                dlg._fallback_by_camera[cid] = stream
                stream.start()
                entry["status"].setText("RTSP DIRETO — fallback")
            except Exception as exc:
                dlg._live_started.discard(cid)
                if stream is not None:
                    dlg._fallback_by_camera.pop(cid, None)
                    try:
                        dlg._streams.remove(stream)
                    except ValueError:
                        pass
                    try:
                        dlg._fallback_released_streams.add(stream)
                    except TypeError:
                        pass
                if sig is not None:
                    try:
                        dlg._sigs.remove(sig)
                    except ValueError:
                        pass
                with dlg._fallback_count_lock:
                    dlg._fallback_count = max(0, dlg._fallback_count - 1)
                entry["retry_at"] = time.monotonic() + 8.0
                entry["status"].setText("FALHA DE CONEXÃO — nova tentativa em 8 s")
                entry["view"].setText(rv.redact(str(exc)))

        def tick():
            try:
                rec_status = {}
                try:
                    from core.residential_recorder import get_recorder_manager
                    rec_status = get_recorder_manager().status()
                except Exception:
                    pass
                for entry in dlg._tiles:
                    cam, cid, lbl = entry["camera"], entry["id"], entry["view"]
                    if cam is None or not cid:
                        continue
                    stream = dlg._fallback_by_camera.get(cid)
                    if stream is not None and not stream.running:
                        dlg._fallback_by_camera.pop(cid, None)
                        dlg._live_started.discard(cid)
                        release_fallback_slot(stream)
                        try:
                            dlg._streams.remove(stream)
                        except ValueError:
                            pass
                        error = str(getattr(stream, "status", "") or "")
                        entry["status"].setText(
                            "SINAL PERDIDO — reconectando" if not error else rv.redact(error)
                        )
                        lbl.setText("Conexão encerrada. Nova tentativa em 5 segundos...")
                        entry["retry_at"] = time.monotonic() + 5.0
                    safe = re.sub(r"[^a-zA-Z0-9_-]", "_", cid)[:24]
                    jpeg = None
                    try:
                        latest = rv.RECORDINGS_DIR / f"{safe}_latest.jpg"
                        if latest.exists() and time.time() - latest.stat().st_mtime < 6:
                            jpeg = latest.read_bytes()
                    except Exception:
                        pass
                    if not jpeg:
                        frame = rv.get_latest_frame(cid, max_age_s=6.0)
                        if frame and frame.get("jpeg"):
                            jpeg = bytes(frame["jpeg"])
                    if jpeg and render_frame(lbl, jpeg):
                        # O monitor/gravador voltou a fornecer frames: encerra o
                        # fallback RTSP desta câmera para não manter conexão duplicada.
                        shared_stream = dlg._fallback_by_camera.pop(cid, None)
                        if shared_stream is not None:
                            stop_stream_async(shared_stream)
                            dlg._live_started.discard(cid)
                            try:
                                dlg._streams.remove(shared_stream)
                            except ValueError:
                                pass
                        entry["status"].setText("AO VIVO • FRAME COMPARTILHADO")
                    elif not (rec_status.get(cid) or {}).get("running"):
                        start_fallback(entry)
                    else:
                        entry["status"].setText("GRAVADOR ATIVO • AGUARDANDO FRAME")
            except Exception:
                pass

        layout_choice.currentIndexChanged.connect(lambda *_: (rebuild_tiles(), tick()))
        rebuild_tiles()
        timer = QTimer(dlg)
        timer.setInterval(1500)
        timer.timeout.connect(tick)
        dlg._grid_timer = timer
        timer.start()
        tick()

        def close_all(*_):
            timer.stop()
            stop_fallbacks()
        dlg.finished.connect(close_all)
        dlg.setModal(False)
        self._grid_dialog = dlg
        dlg.finished.connect(lambda *_: setattr(self, "_grid_dialog", None))
        dlg.show()

    def hideEvent(self, event):
        self.stop_ptz()
        self._exit_fullscreen_view()
        self.stop_live()
        super().hideEvent(event)

    def _camera_dialog(self, camera=None):
        """Collect camera fields without pre-filling or displaying secrets."""
        editing = camera is not None
        dialog = QDialog(self)
        dialog.setWindowTitle("Editar câmera" if editing else "Adicionar câmera")
        dialog.setMinimumWidth(420)
        dialog.setStyleSheet(
            f"QDialog {{ background: rgba(0, 8, 14, 250); color: {C.TEXT}; }}"
            f"QLabel {{ color: {C.TEXT}; }}"
            f"QLineEdit, QComboBox {{ color: {C.TEXT}; background: rgba(0, 20, 28, 220); "
            f"border: 1px solid {C.BORDER}; padding: 6px; }}"
            f"QCheckBox {{ color: {C.TEXT}; }}"
        )
        form = QFormLayout(dialog)
        name = QLineEdit(str((camera or {}).get("name", "")))
        host = QLineEdit(str((camera or {}).get("host", "")))
        port = QLineEdit(str((camera or {}).get("port", 554 if (camera or {}).get("kind") != "ip" else 80)))
        path = QLineEdit(str((camera or {}).get("path", "/stream")))
        username = QLineEdit(str((camera or {}).get("username", "")))
        password = QLineEdit()
        password.setEchoMode(QLineEdit.EchoMode.Password)
        password.setPlaceholderText(
            "Deixe vazio para manter a senha atual" if editing
            else "Opcional; será armazenada cifrada"
        )
        kind = QComboBox()
        kind.addItem("IP / HTTP", "ip")
        kind.addItem("RTSP", "rtsp")
        kind.addItem("ONVIF", "onvif")
        idx = kind.findData(str((camera or {}).get("kind", "ip")))
        if idx >= 0:
            kind.setCurrentIndex(idx)
        enabled = QCheckBox("Câmera habilitada para monitoramento")
        enabled.setChecked(bool((camera or {}).get("enabled", False)))
        form.addRow("Nome", name)
        form.addRow("Endereço IP / host", host)
        form.addRow("Tipo", kind)
        form.addRow("Porta", port)
        form.addRow("Caminho do stream", path)
        form.addRow("Usuário", username)
        form.addRow("Senha", password)
        form.addRow("", enabled)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save |
            QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        try:
            port_value = int(port.text().strip())
        except ValueError:
            QMessageBox.warning(self, "Porta inválida", "Informe uma porta numérica entre 1 e 65535.")
            return None
        if not 1 <= port_value <= 65535:
            QMessageBox.warning(self, "Porta inválida", "A porta deve estar entre 1 e 65535.")
            return None
        fields = {
            "name": name.text().strip(),
            "host": host.text().strip(),
            "kind": kind.currentData(),
            "port": port_value,
            "path": path.text().strip() or "/stream",
            "username": username.text().strip(),
            "enabled": enabled.isChecked(),
        }
        if password.text():
            fields["password"] = password.text()
        if not fields["name"] or not fields["host"]:
            QMessageBox.warning(self, "Dados incompletos", "Informe o nome e o IP/host da câmera.")
            return None
        return fields

    def add_camera(self):
        from core import residential_vision as rv
        fields = self._camera_dialog()
        if fields is None:
            return
        try:
            rv.add_camera(**fields)
        except Exception as exc:
            QMessageBox.warning(self, "Não foi possível cadastrar", rv.redact(str(exc)))
            return
        self._message.setText("Câmera cadastrada. Teste a conexão antes de ativar a vigilância.")
        self.refresh()

    def edit_camera(self, camera):
        from core import residential_vision as rv
        fields = self._camera_dialog(camera)
        if fields is None:
            return
        try:
            rv.update_camera(camera["id"], **fields)
        except Exception as exc:
            QMessageBox.warning(self, "Não foi possível salvar", rv.redact(str(exc)))
            return
        self._message.setText("Configurações da câmera atualizadas.")
        self.refresh()

    def remove_camera(self, camera_id: str):
        from core import residential_vision as rv
        camera = next((c for c in rv.public_cameras() if c.get("id") == camera_id), None)
        if camera is None:
            self.refresh()
            return
        answer = QMessageBox.question(
            self, "Remover câmera",
            f"Remover \"{camera.get('name', 'Câmera')}\" da configuração do Jarvis?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        if rv.remove_camera(camera_id):
            self._message.setText("Câmera removida da configuração do Jarvis.")
        else:
            self._message.setText("A câmera não foi encontrada.")
        self.refresh()

    def test_camera(self, camera_id: str):
        button = self._rows.get(camera_id)
        if button is not None:
            button.setEnabled(False)
            button.setText("TESTANDO…")
        self._message.setText("Testando a conexão em segundo plano…")

        def work():
            from core import residential_vision as rv
            try:
                cam = next(
                    (item for item in rv.load_cameras(include_secrets=True)
                     if item.get("id") == camera_id), None
                )
                if cam is None:
                    message = "Câmera não encontrada."
                else:
                    result = rv.test_camera(cam, timeout=4.0)
                    if result.get("ok"):
                        message = (
                            f"Conexão OK — {result.get('width')}×{result.get('height')} "
                            f"em {result.get('latency_ms')} ms."
                        )
                    else:
                        message = "Falha no teste: " + rv.redact(result.get("error", "sem detalhes"))
            except Exception as exc:
                message = "Falha no teste: " + rv.redact(str(exc))
            self._test_done.emit(camera_id, message)

        threading.Thread(target=work, daemon=True, name="JarvisCameraTest").start()

    def _on_test_done(self, camera_id: str, message: str):
        button = self._rows.get(camera_id)
        if button is not None:
            button.setEnabled(True)
            button.setText("TESTAR")
        self._message.setText(message)
        self.refresh()

    def toggle_camera_recorder(self, camera_id: str):
        try:
            from core.residential_recorder import get_recorder_manager
            mgr = get_recorder_manager()
            st = mgr.status().get(str(camera_id), {})
            if st.get('running'):
                mgr.stop_camera(str(camera_id))
                self._message.setText('Gravador RTSP da câmera parado.')
            else:
                mgr.start_camera(str(camera_id))
                self._message.setText('Gravador RTSP da câmera iniciado.')
        except Exception as e:
            self._message.setText(f'Falha no gravador da câmera: {e}')
        self.refresh()

    def toggle_recorder(self):
        try:
            from core.residential_recorder import get_recorder_manager
            mgr = get_recorder_manager()
            st = mgr.status()
            running = any(v.get('running') for v in st.values()) if st else False
            if running:
                mgr.stop_all()
                self._message.setText('Gravador RTSP 24/7 parado.')
            else:
                mgr.start_all()
                self._message.setText('Gravador RTSP 24/7 iniciado (segmentos com audio/FPS real quando suportado).')
        except Exception as e:
            self._message.setText(f'Falha no gravador RTSP: {e}')
        self.refresh()

    def discover(self):
        self._discover_btn.setEnabled(False)
        self._message.setText("Procurando dispositivos ONVIF na rede local…")

        def work():
            from core import residential_vision as rv
            try:
                found = rv.discover_onvif(timeout=3.0)
                if found:
                    message = "Dispositivos encontrados: " + ", ".join(
                        item.get("host", "") for item in found[:12]
                    )
                else:
                    message = "Nenhuma câmera ONVIF respondeu na rede local."
            except Exception as exc:
                message = "Falha na descoberta ONVIF: " + rv.redact(str(exc))
            self._discovery_done.emit(message)

        threading.Thread(target=work, daemon=True, name="JarvisONVIFDiscovery").start()

    def _on_discovery_done(self, message: str):
        self._discover_btn.setEnabled(True)
        self._message.setText(message)

    def toggle_watch(self):
        from core import residential_vision as rv

        cameras = rv.public_cameras()
        if not cameras:
            self._message.setText("Cadastre uma câmera antes de iniciar a vigilância.")
            return
        monitor = rv.ResidentialMonitor.shared()
        if monitor.running:
            rv.set_monitoring(enabled=False)
            monitor.stop()
            self._message.setText("Vigilância residencial desligada.")
        else:
            rv.set_monitoring(enabled=True)
            monitor.start()
            self._message.setText("Vigilância residencial ativada.")
        self.refresh()
