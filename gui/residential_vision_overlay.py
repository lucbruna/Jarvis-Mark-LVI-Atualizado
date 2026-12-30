"""Current Qt HUD panel for local residential/IP camera management.

The panel deliberately consumes only public camera records for display. Camera
credentials are read inside a short-lived worker only when a connection test
is requested; they are never placed in widget text or signal payloads.
"""
from __future__ import annotations

import threading

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
    QFrame, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton,
    QScrollArea, QVBoxLayout, QWidget,
)

from gui.theme import C
from gui.style import hud_font


class ResidentialVisionOverlay(QWidget):
    """Read-safe camera dashboard with bounded background tests/discovery."""

    _test_done = pyqtSignal(str, str)
    _discovery_done = pyqtSignal(str)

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
        self._test_done.connect(self._on_test_done)
        self._discovery_done.connect(self._on_discovery_done)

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
        actions.addWidget(self._add_btn)
        actions.addWidget(self._refresh_btn)
        actions.addWidget(self._discover_btn)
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
            edit = self._action_button("EDITAR", lambda _=False, item=dict(cam): self.edit_camera(item))
            remove = self._action_button("REMOVER", lambda _=False, cid=cam["id"]: self.remove_camera(cid))
            controls.addWidget(test)
            controls.addWidget(edit)
            controls.addWidget(remove)
            layout.addLayout(controls)
            self._rows[cam["id"]] = test
            self._camera_layout.addWidget(row)
        self._camera_layout.addStretch(1)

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
