"""Current Qt HUD panel for local residential/IP camera management.

The panel deliberately consumes only public camera records for display. Camera
credentials are read only inside short-lived connection/stream workers; they
are never placed in widget text or signal payloads.
"""
from __future__ import annotations

import threading
import time

from PyQt6.QtCore import Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QFont, QPixmap
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
    QFrame, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton,
    QListWidget, QListWidgetItem, QScrollArea, QVBoxLayout, QWidget,
)

from gui.theme import C
from gui.style import hud_font


class ResidentialVisionOverlay(QWidget):
    """Read-safe camera dashboard with bounded background tests/discovery."""

    _test_done = pyqtSignal(str, str)
    _discovery_done = pyqtSignal(str)
    _stream_frame = pyqtSignal(bytes)
    _stream_dual_frame = pyqtSignal(bytes, bytes)
    _stream_state = pyqtSignal(str)
    _stream_finished = pyqtSignal(str)
    _record_state = pyqtSignal(str)

    _OW = 620
    _OH = 520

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
        self.setFixedSize(self._OW, self._OH)
        self._rows = {}
        self._stream_stop = threading.Event()
        self._stream_thread = None
        self._stream_camera_id = None
        self._pending_camera_id = None
        self._stream_failed = False
        self._record_start = threading.Event()
        self._record_stop = threading.Event()
        self._recording_requested = False
        self._test_done.connect(self._on_test_done)
        self._discovery_done.connect(self._on_discovery_done)
        self._stream_frame.connect(self._on_stream_frame)
        self._stream_dual_frame.connect(self._on_stream_dual_frame)
        self._stream_state.connect(self._on_stream_state)
        self._stream_finished.connect(self._on_stream_finished)
        self._record_state.connect(self._on_record_state)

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
        root.addLayout(live_header)

        live_views = QHBoxLayout()
        live_view_style = (
            f"color: {C.TEXT_DIM}; background: rgba(0, 12, 18, 230); "
            f"border: 1px solid {C.BORDER};"
        )
        self._live_fixed_view = QLabel("LENTE FIXA\\nAguardando transmissão")
        self._live_ptz_view = QLabel("LENTE PTZ\\nAguardando transmissão")
        for view in (self._live_fixed_view, self._live_ptz_view):
            view.setAlignment(Qt.AlignmentFlag.AlignCenter)
            view.setMinimumHeight(170)
            view.setMaximumHeight(250)
            view.setStyleSheet(live_view_style)
            live_views.addWidget(view, 1)
        root.addLayout(live_views)
        live_controls = QHBoxLayout()
        self._live_camera = QComboBox()
        self._live_camera.setMinimumWidth(180)
        self._live_camera.setStyleSheet(
            f"QComboBox {{ color: {C.TEXT}; background: rgba(0, 20, 28, 220); "
            f"border: 1px solid {C.BORDER}; padding: 5px; }}"
        )
        self._live_camera.currentIndexChanged.connect(self._on_live_camera_changed)
        self._live_start_btn = self._action_button("▶ AO VIVO", self.start_live)
        self._live_stop_btn = self._action_button("■ PARAR", self.stop_live)
        self._record_btn = self._action_button("● GRAVAR", self.toggle_recording)
        self._live_stop_btn.setEnabled(False)
        live_controls.addWidget(self._live_camera, 1)
        live_controls.addWidget(self._live_start_btn)
        live_controls.addWidget(self._live_stop_btn)
        live_controls.addWidget(self._record_btn)
        root.addLayout(live_controls)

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

        actions = QHBoxLayout()
        self._add_btn = self._action_button("+ ADICIONAR", self.add_camera)
        self._refresh_btn = self._action_button("ATUALIZAR", self.refresh)
        self._discover_btn = self._action_button("DESCOBRIR ONVIF", self.discover)
        self._watch_btn = self._action_button("INICIAR VIGILÂNCIA", self.toggle_watch)
        self._record_history_btn = self._action_button("GRAVAÇÕES", self.show_recording_history)
        actions.addWidget(self._add_btn)
        actions.addWidget(self._refresh_btn)
        actions.addWidget(self._discover_btn)
        actions.addWidget(self._record_history_btn)
        actions.addWidget(self._watch_btn)
        root.addLayout(actions)

        self.refresh()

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
        monitor = rv.ResidentialMonitor.shared()
        status = monitor.camera_status()
        self._summary.setText(
            f"{len(cameras)} câmera(s) cadastrada(s)  •  "
            f"Vigilância: {'ATIVA' if monitor.running else 'DESLIGADA'}  •  "
            "Motor de câmeras: disponível sob demanda"
        )
        self._watch_btn.setText(
            "DESLIGAR VIGILÂNCIA" if monitor.running else "INICIAR VIGILÂNCIA"
        )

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
            name = QLabel(
                f"{cam.get('name', 'Câmera')}  •  {cam.get('host', 'IP não informado')}\n"
                f"{str(cam.get('kind', 'ip')).upper()}  •  "
                f"{'ATIVA' if cam.get('enabled') else 'PAUSADA'}  •  "
                f"{status.get(cam.get('id'), {}).get('state', 'sem leitura')}"
            )
            name.setWordWrap(True)
            name.setFont(hud_font(8))
            name.setStyleSheet(f"color: {C.TEXT}; background: transparent; border: none;")
            layout.addWidget(name, 1)
            test = self._action_button("TESTAR", lambda _=False, cid=cam["id"]: self.test_camera(cid))
            controls = QVBoxLayout()
            live = self._action_button("AO VIVO", lambda _=False, cid=cam["id"]: self.start_live(cid))
            edit = self._action_button("EDITAR", lambda _=False, item=dict(cam): self.edit_camera(item))
            remove = self._action_button("REMOVER", lambda _=False, cid=cam["id"]: self.remove_camera(cid))
            controls.addWidget(live)
            controls.addWidget(test)
            controls.addWidget(edit)
            controls.addWidget(remove)
            layout.addLayout(controls)
            self._rows[cam["id"]] = test
            self._camera_layout.addWidget(row)
        self._camera_layout.addStretch(1)

    def start_live(self, camera_id=None):
        """Open one registered LAN camera stream without blocking the Qt UI."""
        from core import residential_vision as rv

        camera_id = camera_id or self._live_camera.currentData()
        if not camera_id:
            self._message.setText("Cadastre ou selecione uma câmera primeiro.")
            return
        selected_index = self._live_camera.findData(camera_id)
        if selected_index >= 0 and selected_index != self._live_camera.currentIndex():
            self._live_camera.blockSignals(True)
            self._live_camera.setCurrentIndex(selected_index)
            self._live_camera.blockSignals(False)
        if self._stream_thread and self._stream_thread.is_alive():
            if self._stream_camera_id == camera_id:
                return
            self._pending_camera_id = camera_id
            self._record_stop.set()
            self._recording_requested = False
            self._record_btn.setText("● GRAVAR")
            self._stream_stop.set()
            self._live_start_btn.setEnabled(False)
            self._live_stop_btn.setEnabled(False)
            self._live_status.setText("TROCANDO CÂMERA…")
            self._set_live_message("Encerrando a câmera anterior e conectando à próxima…")
            self._message.setText("Alternando transmissão automaticamente.")
            return
        self._stream_stop = threading.Event()
        self._record_start.clear()
        self._record_stop.clear()
        self._recording_requested = False
        self._record_btn.setText("● GRAVAR")
        self._stream_camera_id = camera_id
        self._stream_failed = False
        self._live_start_btn.setEnabled(False)
        self._live_stop_btn.setEnabled(True)
        self._live_status.setText("CONECTANDO…")
        self._set_live_message("Conectando à câmera da rede local…")
        stop_event = self._stream_stop

        def work():
            cap = None
            writer = None
            saved_path = None
            failed = False
            try:
                cam = next(
                    (item for item in rv.load_cameras(include_secrets=True)
                     if item.get("id") == camera_id), None
                )
                if cam is None:
                    raise RuntimeError("Câmera não encontrada.")
                url = rv.camera_url(cam)
                cap = rv._open_capture(
                    url, open_timeout_ms=5000, read_timeout_ms=5000,
                    allowed_subnets=cam.get("allowed_subnets"),
                )
                if not cap.isOpened():
                    raise RuntimeError("A câmera não aceitou a conexão de vídeo.")
                self._stream_state.emit("AO VIVO")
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
                    if self._record_stop.is_set() and writer is None:
                        self._record_start.clear()
                        self._record_stop.clear()
                        self._record_state.emit("CANCELADA")
                    if self._record_start.is_set() and writer is None:
                        self._record_start.clear()
                        from core import residential_recording as recording
                        saved_path = recording.recording_path(rv.SNAPSHOT_DIR, camera_id)
                        fps = cap.get(cv2.CAP_PROP_FPS)
                        writer = recording.open_mp4_writer(
                            cv2, saved_path, frame, fps=fps
                        )
                        self._record_state.emit("GRAVANDO")
                    if self._record_stop.is_set() and writer is not None:
                        self._record_stop.clear()
                        writer.release()
                        writer = None
                        self._record_state.emit("SALVO:" + str(saved_path))
                    if writer is not None:
                        writer.write(frame)
                    dual_frames = (
                        rv.split_dual_lens_frame(frame)
                        if cam.get("split_dual_lens", False) else None
                    )
                    if dual_frames is not None:
                        fixed_frame, ptz_frame = dual_frames
                        fixed_ok, fixed_encoded = cv2.imencode(
                            ".jpg", fixed_frame, [int(cv2.IMWRITE_JPEG_QUALITY), 78]
                        )
                        ptz_ok, ptz_encoded = cv2.imencode(
                            ".jpg", ptz_frame, [int(cv2.IMWRITE_JPEG_QUALITY), 78]
                        )
                        if fixed_ok and ptz_ok:
                            self._stream_dual_frame.emit(
                                fixed_encoded.tobytes(), ptz_encoded.tobytes()
                            )
                            last_frame = now
                    else:
                        ok, encoded = cv2.imencode(
                            ".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 78]
                        )
                        if ok:
                            self._stream_frame.emit(encoded.tobytes())
                            last_frame = now
            except Exception as exc:
                failed = True
                self._record_state.emit("ERRO:" + rv.redact(str(exc)))
                self._stream_state.emit("ERRO: " + rv.redact(str(exc)))
            finally:
                if writer is not None:
                    try:
                        writer.release()
                    except Exception:
                        pass
                    if saved_path is not None:
                        self._record_state.emit("SALVO:" + str(saved_path))
                if cap is not None:
                    try:
                        cap.release()
                    except Exception:
                        pass
                if not failed:
                    self._stream_state.emit("OFFLINE")
                self._stream_finished.emit(camera_id)

        self._stream_thread = threading.Thread(
            target=work, daemon=True, name="JarvisResidentialLiveStream"
        )
        self._stream_thread.start()

    def toggle_recording(self):
        if not self._stream_thread or not self._stream_thread.is_alive():
            self._message.setText("Inicie uma transmissão ao vivo antes de gravar.")
            return
        if self._recording_requested:
            self._recording_requested = False
            self._record_stop.set()
            self._record_btn.setText("● GRAVAR")
            self._message.setText("Finalizando e salvando a gravação…")
        else:
            self._recording_requested = True
            self._record_stop.clear()
            self._record_start.set()
            self._record_btn.setText("■ PARAR REC")
            self._message.setText("Preparando gravação MP4 local…")

    def _on_record_state(self, state: str):
        if state == "GRAVANDO":
            self._record_btn.setText("■ PARAR REC")
            self._message.setText("Gravação local em andamento.")
        elif state.startswith("SALVO:"):
            self._recording_requested = False
            self._record_btn.setText("● GRAVAR")
            self._message.setText("Vídeo salvo em: " + state[6:])
        elif state == "CANCELADA" or state.startswith("ERRO:"):
            self._recording_requested = False
            self._record_btn.setText("● GRAVAR")
            self._message.setText(
                "Gravação cancelada." if state == "CANCELADA"
                else "Falha na gravação: " + state[5:]
            )

    def stop_live(self):
        self._pending_camera_id = None
        self._record_stop.set()
        self._recording_requested = False
        self._record_btn.setText("● GRAVAR")
        self._stream_stop.set()
        self._live_stop_btn.setEnabled(False)
        self._live_status.setText("ENCERRANDO…")
        self._set_live_message("Transmissão encerrada")

    def _on_live_camera_changed(self, _index):
        camera_id = self._live_camera.currentData()
        if camera_id and self._stream_camera_id and camera_id != self._stream_camera_id:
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
            if not self._stream_failed:
                self._live_status.setText("OFFLINE")

    def _set_live_message(self, message: str):
        for view in (self._live_fixed_view, self._live_ptz_view):
            view.clear()
            view.setText(message)

    @staticmethod
    def _load_frame_pixmap(data: bytes):
        pixmap = QPixmap()
        return pixmap if pixmap.loadFromData(data) else None

    def _on_stream_frame(self, data: bytes):
        pixmap = self._load_frame_pixmap(data)
        if pixmap is None:
            return
        self._live_fixed_view.clear()
        self._live_fixed_view.setText("LENTE FIXA\\nNão separada neste fluxo")
        self._live_ptz_view.setPixmap(pixmap.scaled(
            self._live_ptz_view.size(), Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        ))

    def _on_stream_dual_frame(self, fixed_data: bytes, ptz_data: bytes):
        fixed = self._load_frame_pixmap(fixed_data)
        ptz = self._load_frame_pixmap(ptz_data)
        if fixed is None or ptz is None:
            return
        self._live_fixed_view.setPixmap(fixed.scaled(
            self._live_fixed_view.size(), Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        ))
        self._live_ptz_view.setPixmap(ptz.scaled(
            self._live_ptz_view.size(), Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        ))

    def _on_stream_state(self, message: str):
        if message.startswith("ERRO:"):
            self._stream_failed = True
            self._message.setText(message)
            self._live_status.setText("FALHA")
        elif message == "AO VIVO":
            self._live_status.setText("AO VIVO")
            self._message.setText("Transmissão recebida da câmera.")
        else:
            self._live_status.setText("OFFLINE")
            self._live_start_btn.setEnabled(True)
            self._live_stop_btn.setEnabled(False)

    def hideEvent(self, event):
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
        split_lenses = QCheckBox(
            "Separar duas lentes (somente se o fluxo vier empilhado verticalmente)"
        )
        split_lenses.setChecked(bool((camera or {}).get("split_dual_lens", False)))
        form.addRow("Nome", name)
        form.addRow("Endereço IP / host", host)
        form.addRow("Tipo", kind)
        form.addRow("Porta", port)
        form.addRow("Caminho do stream", path)
        form.addRow("Usuário", username)
        form.addRow("Senha", password)
        form.addRow("", enabled)
        form.addRow("", split_lenses)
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
            "split_dual_lens": split_lenses.isChecked(),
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

    def show_recording_history(self):
        from core import residential_recording as recording
        from core import residential_vision as rv

        dialog = QDialog(self)
        dialog.setWindowTitle("HISTÓRICO DE GRAVAÇÕES")
        dialog.setMinimumSize(460, 320)
        layout = QVBoxLayout(dialog)
        hint = QLabel("Vídeos MP4 salvos localmente. Dê dois cliques para abrir no reprodutor padrão.")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        listing = QListWidget(dialog)
        files = recording.list_recordings(rv.SNAPSHOT_DIR)
        for path in files:
            item = QListWidgetItem(path.name)
            item.setData(Qt.ItemDataRole.UserRole, str(path))
            listing.addItem(item)
        if not files:
            listing.addItem("Nenhuma gravação encontrada.")
        listing.itemDoubleClicked.connect(
            lambda item: QDesktopServices.openUrl(
                QUrl.fromLocalFile(item.data(Qt.ItemDataRole.UserRole))
            ) if item.data(Qt.ItemDataRole.UserRole) else None
        )
        layout.addWidget(listing)
        close = self._action_button("FECHAR", dialog.accept)
        layout.addWidget(close)
        dialog.exec()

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
