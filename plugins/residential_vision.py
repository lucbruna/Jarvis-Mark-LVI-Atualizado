"""
plugins/residential_vision.py - Voz e ferramentas para Segurança Residencial.

Ponte entre o assistente e core/residential_vision.py: permite cadastrar,
testar, listar e inspecionar câmeras Wi-Fi/IP/ONVIF da rede local, além de
ligar/desligar a vigilância e consultar eventos. Nenhuma credencial sai do
núcleo ou aparece na resposta ao modelo. HUD e plugin compartilham a mesma
instância de ResidentialMonitor.
"""
from __future__ import annotations

from core import residential_vision as rv

PLUGIN = {
    "name": "residential_vision",
    "description": (
        "Manage home/residential Wi-Fi and IP security cameras on the local "
        "network: list cameras, add by IP/RTSP or discover ONVIF, test the "
        "connection, take a snapshot, start or stop motion/person watching, "
        "and read recent security events. Use for 'câmeras de casa', "
        "'testar a câmera do portão', 'descobrir câmeras ONVIF', "
        "'status da segurança residencial', 'eventos das câmeras'."
    ),
    "brief": "Wi-Fi/IP/ONVIF camera registration, testing, watching and events.",
    "tier": "extra",
    "behavior": "NON_BLOCKING",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": (
                    "status | list | add | remove | test | snapshot | events | "
                    "discover | start_watch | stop_watch"
                ),
                "enum": ["status", "list", "add", "remove", "test", "snapshot",
                         "events", "discover", "start_watch", "stop_watch"],
            },
            "camera_id": {"type": "STRING", "description": "ID da câmera cadastrada."},
            "name": {"type": "STRING", "description": "Apelido da câmera (ex.: Portão)."},
            "kind": {"type": "STRING", "description": "ip | rtsp | onvif",
                     "enum": ["ip", "rtsp", "onvif"]},
            "host": {"type": "STRING", "description": "IP ou hostname na rede local."},
            "url": {"type": "STRING", "description": "URL RTSP/HTTP completa da câmera."},
            "port": {"type": "INTEGER", "description": "Porta (padrão 554 para RTSP/ONVIF)."},
            "path": {"type": "STRING", "description": "Caminho do stream (ex.: /stream)."},
            "username": {"type": "STRING", "description": "Usuário da câmera."},
            "password": {"type": "STRING", "description": "Senha da câmera (cifrada em repouso)."},
            "timeout": {"type": "NUMBER", "description": "Timeout do teste/descoberta em segundos."},
            "limit": {"type": "INTEGER", "description": "Número máximo de eventos."},
        },
        "required": ["action"],
    },
}

PLUGIN_SETTINGS = {
    "namespace": "residential_vision",
    "title": "Visão e Segurança Residencial",
    "fields": [
        {"key": "monitor_interval", "label": "Intervalo de verificação (s)",
         "type": "number", "default": 1.5},
        {"key": "announce_events", "label": "Anunciar eventos por voz",
         "type": "bool", "default": True},
    ],
}

_player = None


def _settings() -> dict:
    try:
        from memory.config_manager import get_plugin_config
        return get_plugin_config("residential_vision") or {}
    except Exception:
        return {}


def _monitor():
    """Instância única compartilhada com o painel do HUD."""
    cfg = _settings()
    try:
        interval = float(cfg.get("monitor_interval", 1.5))
    except (TypeError, ValueError):
        interval = 1.5
    mon = rv.ResidentialMonitor.shared()
    mon.interval = max(0.3, interval)
    return mon


def _on_event(event: dict) -> None:
    if not _settings().get("announce_events", True):
        return
    if event.get("kind") == "persistence_error":
        msg = f"ALERTA: falha ao salvar histórico de segurança ({rv.redact(str(event.get('detail', '')))})"
    else:
        msg = (f"ALERTA: {event.get('camera_name', 'Câmera')} — "
               f"{event.get('kind', 'evento')}.")
    ui = _player
    if ui is not None and hasattr(ui, "event_announced"):
        try:
            ui.event_announced.emit(msg)
        except Exception:
            pass


def _ensure_listener(player=None):
    global _player
    if player is not None:
        _player = player
    _monitor().add_listener(_on_event)


def _find(camera_id: str):
    for cam in rv.load_cameras():
        if cam.get("id") == str(camera_id):
            return cam
    return None


def _resolve_camera(p, cams: list[dict]):
    """Resolve câmera alvo sem cair silenciosamente em outra câmera."""
    target = str(p.get("camera_id") or "").strip()
    if target:
        for cam in cams:
            if cam["id"] == target:
                return cam
        return None
    if len(cams) == 1:
        return cams[0]
    return None


def _safe_error(exc: Exception, secrets=()) -> str:
    return rv.redact(str(exc), secrets)


def run(parameters, player=None, session_memory=None) -> str:
    p = dict(parameters or {})
    action = str(p.get("action") or "status").strip().lower()
    secret = str(p.get("password") or "")

    try:
        if action in ("status", "list"):
            cams = rv.public_cameras()
            mon = _monitor()
            watching = mon.running
            status = mon.camera_status()
            head = (f"{len(cams)} câmera(s) cadastrada(s); vigilância "
                    f"{'ATIVA' if watching else 'DESLIGADA'}; "
                    f"processamento: {rv.hardware_info()['backend']}.")
            lines = [head]
            for c in cams:
                st = status.get(c["id"], {}).get("state", "")
                extra = " (monitorada)"
                if st == "offline":
                    extra += " / OFFLINE"
                lines.append(
                    f"- {c['name']} [{c['id']}] {c['kind']} {c['host']}"
                    f"{extra if c.get('enabled') else ''}"
                )
            return "\n".join(lines)

        if action == "discover":
            found = rv.discover_onvif(timeout=float(p.get("timeout") or 2.0))
            if not found:
                return "Nenhuma câmera ONVIF encontrada na rede local."
            return "Câmeras ONVIF descobertas:\n" + "\n".join(
                f"- {x['host']} → {x['onvif_url']}" for x in found[:12]
            )

        if action == "add":
            cam = rv.add_camera(
                name=p.get("name"), kind=p.get("kind", "ip"),
                host=p.get("host"), url=p.get("url"),
                port=p.get("port"), path=p.get("path"),
                username=p.get("username"), password=secret,
            )
            return (f"Câmera '{cam['name']}' cadastrada (id {cam['id']}). "
                    "Senha cifrada; vigilância desligada até ser ativada.")

        if action == "remove":
            cid = str(p.get("camera_id") or "").strip()
            if not cid:
                return "Informe o camera_id da câmera a remover."
            if rv.remove_camera(cid):
                return "Câmera removida."
            return "Câmera não encontrada."

        if action in ("test", "snapshot"):
            cams = rv.public_cameras()
            cam = _resolve_camera(p, cams)
            if cam is None:
                return ("Câmera não encontrada; informe o camera_id."
                        if p.get("camera_id") or len(cams) > 1
                        else "Nenhuma câmera cadastrada.")
            full = next((c for c in rv.load_cameras(include_secrets=True)
                         if c["id"] == cam["id"]), None)
            if full is None:
                return "Câmera não encontrada."
            if action == "test":
                res = rv.test_camera(full, timeout=float(p.get("timeout") or 3.0))
                if res["ok"]:
                    return (f"Câmera '{cam['name']}' OK: {res['width']}x{res['height']} "
                            f"em {res['latency_ms']} ms ({res['backend']}).")
                return f"Câmera '{cam['name']}' falhou: {rv.redact(res['error'])}"
            data, res = rv.capture_snapshot(full)
            if data:
                return (f"Snapshot de '{cam['name']}' capturado"
                        + (f" e salvo em {res['path']}." if res.get("path") else "."))
            return f"Não foi possível capturar '{cam['name']}': {rv.redact(res['error'])}"

        if action == "events":
            events = rv.load_events(limit=int(p.get("limit") or 20))
            if not events:
                return "Nenhum evento de segurança registrado."
            return "\n".join(
                f"- {e.get('time', '?')} {e.get('camera_name', '?')}: "
                f"{e.get('kind')} ({e.get('detail', '')})" for e in events
            )

        if action == "start_watch":
            target = str(p.get("camera_id") or "").strip() or None
            cams = rv.public_cameras()
            if not cams:
                return "Cadastre ao menos uma câmera antes de iniciar a vigilância."
            if target is not None and not any(c["id"] == target for c in cams):
                return "Câmera não encontrada; informe um camera_id cadastrado."
            # Preserve câmeras que já estavam ativas antes desta chamada.
            newly_enabled = rv.newly_enabled_camera_ids(cams, target)
            # Não confundir "nenhuma alteração de configuração" com "não há
            # câmeras para monitorar": todas podem já estar habilitadas após
            # uma queda/encerramento do worker. Nesse caso ainda precisamos
            # tentar reerguer o monitor.
            rv.set_monitoring(target, True)
            active_cameras = [
                cam for cam in rv.public_cameras() if cam.get("enabled")
            ]
            if not active_cameras:
                return "Nenhuma câmera está habilitada para vigilância."
            _ensure_listener(player)
            monitor = _monitor()
            if not monitor.start():
                # Só desfaz as flags que esta chamada alterou; preserva as
                # câmeras que já estavam habilitadas antes da tentativa.
                for camera_id in newly_enabled:
                    rv.set_monitoring(camera_id, False)
                return ("Não foi possível iniciar a vigilância: a captura anterior "
                        "ainda está encerrando. Tente novamente em alguns segundos.")
            return f"Vigilância residencial ativa em {len(active_cameras)} câmera(s)."

        if action == "stop_watch":
            target = str(p.get("camera_id") or "").strip() or None
            cams = rv.public_cameras()
            if target is not None and not any(c["id"] == target for c in cams):
                return "Câmera não encontrada; informe um camera_id cadastrado."
            rv.set_monitoring(target, False)
            remaining = [c for c in rv.public_cameras() if c.get("enabled")]
            if not remaining:
                _monitor().stop()
                return "Vigilância residencial desligada."
            return f"Câmera(s) desativada(s); {len(remaining)} ainda monitorada(s)."

        return f"Ação desconhecida: {action}"
    except Exception as e:
        # Nunca devolver senha ou URL completa ao modelo/usuário.
        return f"Segurança residencial: {_safe_error(e, (secret,))}"
