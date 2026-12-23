"""
plugins/residential_vision.py - Voz e ferramentas para Segurança Residencial.

Ponte entre o assistente e core/residential_vision.py: permite cadastrar,
testar, listar e inspecionar câmeras Wi-Fi/IP/ONVIF da rede local, além de
ligar/desligar a vigilância e consultar eventos. Nenhuma credencial sai do
núcleo ou aparece na resposta ao modelo.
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


def _monitor():
    from core.residential_vision import ResidentialMonitor
    from memory.config_manager import get_plugin_config
    cfg = get_plugin_config("residential_vision") or {}
    try:
        interval = float(cfg.get("monitor_interval", 1.5))
    except (TypeError, ValueError):
        interval = 1.5
    monitor = getattr(_monitor, "_instance", None)
    if monitor is None:
        monitor = ResidentialMonitor(interval=interval)
        _monitor._instance = monitor
    return monitor


def _find(camera_id: str):
    for cam in rv.load_cameras():
        if cam.get("id") == str(camera_id):
            return cam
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
            mon = getattr(_monitor, "_instance", None)
            watching = bool(mon and mon.running)
            head = (f"{len(cams)} câmera(s) cadastrada(s); vigilância "
                    f"{'ATIVA' if watching else 'DESLIGADA'}; "
                    f"processamento: {rv.hardware_info()['backend']}.")
            lines = [head]
            for c in cams:
                lines.append(
                    f"- {c['name']} [{c['id']}] {c['kind']} {c['host']}"
                    f"{' (monitorada)' if c.get('enabled') else ''}"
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
            if rv.remove_camera(p.get("camera_id", "")):
                return "Câmera removida."
            return "Câmera não encontrada."

        if action in ("test", "snapshot"):
            cam = _find(str(p.get("camera_id") or ""))
            if cam is None:
                cams = rv.public_cameras()
                cam = cams[0] if cams else None
            if cam is None:
                return "Nenhuma câmera cadastrada."
            full = next((c for c in rv.load_cameras(include_secrets=True)
                         if c["id"] == cam["id"]), cam)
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
            cams = rv.public_cameras()
            if not cams:
                return "Cadastre ao menos uma câmera antes de iniciar a vigilância."
            target = str(p.get("camera_id") or "")
            changed = 0
            full = rv.load_cameras(include_secrets=True)
            for cam in full:
                if not target or cam["id"] == target:
                    cam["enabled"] = True
                    changed += 1
            rv.save_cameras(full)
            _monitor().start()
            return f"Vigilância residencial ativa em {changed} câmera(s)."

        if action == "stop_watch":
            _monitor().stop()
            full = rv.load_cameras(include_secrets=True)
            for cam in full:
                cam["enabled"] = False
            rv.save_cameras(full)
            return "Vigilância residencial desligada."

        return f"Ação desconhecida: {action}"
    except Exception as e:
        # Nunca devolver senha ou URL completa ao modelo/usuário.
        return f"Segurança residencial: {_safe_error(e, (secret,))}"
