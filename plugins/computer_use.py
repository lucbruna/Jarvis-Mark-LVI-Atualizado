"""JARVIS plugin - hardened visual computer use, UIA-first.

Priorizes the Windows UI Automation accessibility tree (core/screen_uia.py,
CPU-first, optional pywinauto) over coordinate guessing. Vision coordinates are
accepted only as a fallback, with strict bounds validation, identity checks
before acting, and an explicit human confirmation gate (core.confirm) for every
click or typed input — never bypassed by the model or by unrestricted mode.

Typed text is never echoed back in the tool result (passwords stay out of the
model transcript and logs). Post-action results are reported honestly with
core.outcome.unverified when the UI cannot be read back.
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import re
import time

from core import confirm, outcome

PLUGIN = {
    "name": "computer_use",
    "description": (
        "Read the Windows accessibility tree (screenview) and act on identified "
        "elements (screenact), with a human confirmation gate for clicks and "
        "typing. Vision coordinates are a validated fallback. Use for "
        "'read the screen', 'click the Save button', 'type in the search box'. "
        "Requires pyautogui; pywinauto enables UI Automation."
    ),
    "brief": "UIA-first screen reading and confirmed computer control.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "screenview | screenact | locate | click | type",
                "enum": ["screenview", "screenact", "locate", "click", "type"],
            },
            "target": {"type": "STRING", "description": "Element name/description, e.g. 'Save button'."},
            "element_id": {"type": "STRING", "description": "Element id from a recent screenview."},
            "action_type": {"type": "STRING", "description": "click | focus | type (used by screenact).", "enum": ["click", "focus", "type"]},
            "text": {"type": "STRING", "description": "Text to type (never returned in the result)."},
            "max_elements": {"type": "INTEGER", "description": "Max UIA elements for screenview (default 200)."},
        },
        "required": [],
    },
    "tier": "extra",
}

_SENSITIVE_WORDS = (
    "password", "senha", "pin", "passphrase", "pagamento", "payment",
    "cartão", "cartao", "card", "banco", "bank", "pix", "transfer",
    "excluir", "apagar", "delete", "remove", "remover", "format",
    "desinstalar", "uninstall", "configurações", "configuracoes", "settings",
    "regedit", "firewall", "administrador", "administrator", "admin",
    "desligar", "shutdown", "reiniciar", "restart", "certificado", "credencial",
)


def _capture():
    try:
        from actions.screen_processor import _capture_screen
        return _capture_screen()
    except Exception:
        return None, None


def _screen_size() -> tuple[int, int]:
    try:
        import pyautogui
        w, h = pyautogui.size()
        return int(w), int(h)
    except Exception:
        try:
            import ctypes
            u = ctypes.windll.user32
            return int(u.GetSystemMetrics(0)), int(u.GetSystemMetrics(1))
        except Exception:
            return 0, 0


def _validate_norm(x, y) -> tuple[float, float] | None:
    try:
        nx, ny = float(x), float(y)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(nx) and math.isfinite(ny)):
        return None
    if not (0.0 <= nx <= 1000.0 and 0.0 <= ny <= 1000.0):
        return None
    return nx, ny


def _validate_px(x: int, y: int, sw: int, sh: int) -> bool:
    return sw > 0 and sh > 0 and 0 <= x < sw and 0 <= y < sh


def _is_sensitive(target: str, text: str = "") -> bool:
    hay = f"{target} {text}".casefold()
    return any(word in hay for word in _SENSITIVE_WORDS)


def _crop_hash(img_bytes: bytes, x: int, y: int, radius: int = 24) -> str:
    try:
        from PIL import Image
        img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
        w, h = img.size
        box = (max(0, x - radius), max(0, y - radius),
               min(w, x + radius), min(h, y + radius))
        return hashlib.sha256(img.crop(box).tobytes()).hexdigest()
    except Exception:
        return ""


def _locate_vision(target: str, img_bytes: bytes, mime: str, sw: int, sh: int
                   ) -> dict:
    prompt = (
        f"Look at this screenshot. Find the UI element described as: '{target}'. "
        "Return ONLY JSON: {\"found\": true/false, \"x\": <0-1000>, \"y\": <0-1000>, "
        "\"label\": \"...\"}. Coordinates are normalized 0-1000 relative to the image."
    )
    from core import gemini
    try:
        from PIL import Image
        img = Image.open(io.BytesIO(img_bytes))
    except Exception:
        img = None
    contents = [prompt, img] if img is not None else [prompt, {"mime_type": mime, "data": img_bytes}]
    resp = gemini.call(contents, tier=gemini.FAST, timeout_ms=20000)
    if resp is None:
        return {"error": "vision model did not answer"}
    text = getattr(resp, "text", None) or ""
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        return {"error": "could not parse vision response"}
    try:
        data = json.loads(m.group(0))
    except Exception:
        return {"error": "invalid JSON from vision model"}
    if not data.get("found"):
        return {"error": f"element not found: {target}"}
    norm = _validate_norm(data.get("x"), data.get("y"))
    if norm is None:
        return {"error": "vision returned out-of-range or non-finite coordinates"}
    nx, ny = norm
    x, y = int(sw * nx / 1000.0), int(sh * ny / 1000.0)
    if not _validate_px(x, y, sw, sh):
        return {"error": "mapped coordinates are outside the screen"}
    return {"x": x, "y": y, "label": str(data.get("label") or target)[:120]}


def _resolve(target: str, element_id: str = "",
             img_bytes: bytes | None = None, mime: str | None = None
             ) -> dict:
    """UIA-first target resolution; vision fallback with UIA cross-check."""
    sw, sh = _screen_size()
    if sw <= 0 or sh <= 0:
        return {"error": "screen size unavailable"}
    try:
        from core import screen_uia
        if screen_uia.available():
            el = screen_uia.get_element(element_id) if element_id else None
            if el and screen_uia.verify_element(element_id):
                x, y = el["center"]
                if _validate_px(x, y, sw, sh):
                    return {"x": x, "y": y, "label": el["name"] or el["control_type"],
                            "source": "uia", "element_id": element_id}
            if target:
                found = screen_uia.find_by_name(target)
                if found:
                    x, y = found["center"]
                    if _validate_px(x, y, sw, sh):
                        return {"x": x, "y": y, "label": found["name"] or found["control_type"],
                                "source": "uia", "element_id": found["id"]}
    except Exception:
        pass

    if not img_bytes:
        img_bytes, mime = _capture()
    if not img_bytes:
        return {"error": "screen capture and UI Automation unavailable"}
    res = _locate_vision(target, img_bytes, mime or "image/png", sw, sh)
    if "error" in res:
        return res
    return {**res, "source": "vision", "crop_hash": _crop_hash(img_bytes, res["x"], res["y"])}


def _verify_before_action(res: dict, before_bytes: bytes | None = None) -> str | None:
    """Confirm the target is still the same element right before acting."""
    if res.get("source") == "uia":
        try:
            from core import screen_uia
            fresh = screen_uia.verify_element(res.get("element_id", ""))
            if fresh is None:
                return "target element changed or disappeared before the action"
            x, y = fresh["center"]
            sw, sh = _screen_size()
            if not _validate_px(x, y, sw, sh):
                return "target element moved outside the screen"
            res["x"], res["y"] = x, y
        except Exception:
            return "could not re-verify the accessibility element"
    else:
        if before_bytes and res.get("crop_hash"):
            now_bytes, _ = _capture()
            if now_bytes and _crop_hash(now_bytes, res["x"], res["y"]) != res["crop_hash"]:
                return "screen region changed between locating and acting"
        try:
            from core import screen_uia
            if screen_uia.available():
                el = screen_uia.element_from_point(res["x"], res["y"])
                name = (el or {}).get("name") or ""
                if name and res.get("label") and name.casefold() not in res["label"].casefold() \
                        and res["label"].casefold() not in name.casefold():
                    return f"element under coordinates changed to '{name[:80]}'"
        except Exception:
            pass
    return None


def _do_click(x: int, y: int) -> bool:
    import pyautogui
    pyautogui.FAILSAFE = True
    pyautogui.moveTo(x, y, duration=0.15)
    pyautogui.click()
    return True


def _do_type(x: int, y: int, text: str) -> bool:
    import pyautogui
    pyautogui.FAILSAFE = True
    pyautogui.click(x, y)
    time.sleep(0.2)
    pyautogui.write(str(text), interval=0.02)
    return True


def _after_action(res: dict) -> dict:
    """Read back what can honestly be observed after an action."""
    facts: dict = {"x": res["x"], "y": res["y"], "source": res["source"]}
    try:
        from core import screen_uia
        if screen_uia.available():
            el = screen_uia.element_from_point(res["x"], res["y"])
            if el:
                facts["uia_element_after"] = (el.get("name") or el.get("control_type"))[:80]
                return facts
    except Exception:
        pass
    return facts


def run(parameters: dict, player=None, session_memory=None) -> str:
    params = parameters or {}
    action = str(params.get("action") or "click").strip().lower()
    target = str(params.get("target") or "").strip()
    element_id = str(params.get("element_id") or "").strip()
    text = str(params.get("text") or "")

    if action not in ("screenview", "screenact", "locate", "click", "type"):
        return outcome.failed("computer_use", f"Unknown action '{action}'")
    if action != "screenview" and not (target or element_id):
        return outcome.failed("computer_use", "target or element_id required")
    if action in ("type", "screenact") and str(params.get("action_type") or "").lower() == "type" \
            and not text:
        return outcome.failed("computer_use", "text required for typing")

    # ── screenview: accessibility tree, CPU-first ───────────────────────────
    if action == "screenview":
        try:
            from core import screen_uia
            if screen_uia.available():
                limit = max(1, min(600, int(params.get("max_elements", 200))))
                items = screen_uia.snapshot(limit)
                compact = [{"id": i["id"], "name": i["name"], "type": i["control_type"],
                            "center": i["center"]} for i in items]
                return outcome.done("computer_use", view="uia", count=len(compact),
                                    elements=compact)
        except Exception:
            pass
        img_bytes, mime = _capture()
        if not img_bytes:
            return outcome.failed("computer_use", "UI Automation and screen capture unavailable")
        return outcome.unverified("computer_use", "UIA unavailable; screenshot only (no element tree)",
                                  view="screenshot", mime=mime)

    try:
        import pyautogui  # noqa: F401
    except ImportError:
        return outcome.failed("computer_use", "pyautogui not installed")

    before_bytes, mime = _capture() if action != "screenview" else (None, None)
    res = _resolve(target, element_id, before_bytes, mime)
    if "error" in res:
        return outcome.failed("computer_use", res["error"])

    sw, sh = _screen_size()
    if not _validate_px(res["x"], res["y"], sw, sh):
        return outcome.failed("computer_use", "coordinates outside screen bounds")
    res["sw"], res["sh"] = sw, sh

    if action == "locate":
        return outcome.done("computer_use", note=f"found '{res['label']}' at ({res['x']},{res['y']})",
                            source=res["source"], element_id=res.get("element_id", ""))

    eff_action = str(params.get("action_type") or action).strip().lower()
    if eff_action not in ("click", "focus", "type"):
        return outcome.failed("computer_use", f"Unknown action_type '{eff_action}'")

    sensitive = _is_sensitive(target, text if eff_action == "type" else "")
    warning = ("⚠ OPERAÇÃO SENSÍVEL (senha/pagamento/exclusão/configuração): "
               "confira antes de confirmar. " if sensitive else "")
    # Never put typed text (which may be a password) into the confirmation banner.
    detail = (f"{warning}{eff_action.upper()} em '{res['label']}' "
              f"na posição ({res['x']},{res['y']}) via {res['source']}."
              + (f" Texto: {len(text)} caracteres (não exibido)." if eff_action == "type" else ""))
    title = f"Confirmar {eff_action} na tela?"
    key = "computer_use_sensitive" if sensitive else "computer_use"

    def _perform() -> str:
        mismatch = _verify_before_action(res, before_bytes)
        if mismatch:
            return outcome.failed("computer_use", mismatch)
        try:
            if eff_action == "focus":
                import pyautogui
                pyautogui.FAILSAFE = True
                pyautogui.moveTo(res["x"], res["y"], duration=0.1)
            elif eff_action == "type":
                _do_type(res["x"], res["y"], text)
            else:
                _do_click(res["x"], res["y"])
        except Exception as e:
            return outcome.failed("computer_use", f"input failed: {e}")
        facts = _after_action(res)
        if eff_action == "type":
            return outcome.unverified(
                "computer_use", "text was sent; target contents could not be read back",
                typed_chars=len(text), text_echoed="false", **facts)
        return outcome.unverified(
            "computer_use", "post-action UI state was not read back reliably",
            **facts)

    # Human gate ALWAYS required; force=True prevents unrestricted_mode bypass.
    return confirm.request(key, title, detail, _perform, force=True)
