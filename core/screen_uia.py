"""core/screen_uia.py - Windows UI Automation snapshot and element verification.

CPU-first: uses the OS accessibility tree (pywinauto UIA backend) when
available, with no GPU, OCR model or screenshot heuristics on the hot path.
OCR / vision remain optional fallbacks in plugins/computer_use.py.

A snapshot assigns each visible, enabled element a short-lived id. Before any
action on an element, `verify_element(id)` re-reads the live UIA tree and
confirms that the same element (same name, control type and bounding box) is
still at that spot — so a click cannot land on a different control because the
UI changed between reading and acting.
"""
from __future__ import annotations

import hashlib
import threading
from typing import Optional

_MAX_ELEMENTS = 600
_lock = threading.RLock()
_snapshot: dict[str, dict] = {}


def available() -> bool:
    """True when pywinauto UIA is importable on this machine."""
    try:
        import sys
        import pywinauto  # noqa: F401
        return sys.platform == "win32"
    except Exception:
        return False


def _rect(el) -> Optional[list[int]]:
    r = getattr(el, "rectangle", None)
    if r is None:
        return None
    try:
        # pywinauto wrappers expose rectangle as a METHOD; the fork original
        # treated it as a property, so _rect always returned None and the
        # snapshot came back empty. Accept both shapes.
        if callable(r):
            r = r()
        return [int(r.left), int(r.top), int(r.right), int(r.bottom)]
    except Exception:
        return None


def _describe(el, index: int) -> Optional[dict]:
    try:
        name = str(el.window_text() or "").strip()
        ctype = str(el.element_info.control_type or "").strip()
        rect = _rect(el)
        if not rect:
            return None
        w, h = rect[2] - rect[0], rect[3] - rect[1]
        if w <= 0 or h <= 0:
            return None
        visible = bool(el.is_visible()) if hasattr(el, "is_visible") else True
        enabled = bool(el.is_enabled()) if hasattr(el, "is_enabled") else True
        if not visible or not enabled:
            return None
        key = f"{ctype}|{name}|{','.join(map(str, rect))}"
        eid = "uia-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]
        return {
            "id": eid,
            "name": name[:200],
            "control_type": ctype,
            "rect": rect,
            "center": [(rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2],
            "enabled": enabled,
            "visible": visible,
            "index": index,
        }
    except Exception:
        return None


def _walk(max_elements: int = _MAX_ELEMENTS) -> list[dict]:
    from pywinauto import Desktop
    desktop = Desktop(backend="uia")
    out: list[dict] = []
    for win in desktop.windows():
        try:
            if not win.is_visible():
                continue
            title = str(win.window_text() or "").strip()
            rect = _rect(win)
            if not rect:
                continue
            out.append({
                "id": "uia-win-" + hashlib.sha256(
                    f"window|{title}|{','.join(map(str, rect))}".encode("utf-8")
                ).hexdigest()[:12],
                "name": title[:200],
                "control_type": "Window",
                "rect": rect,
                "center": [(rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2],
                "enabled": True,
                "visible": True,
                "index": len(out),
            })
            for el in win.descendants():
                if len(out) >= max_elements:
                    return out
                item = _describe(el, len(out))
                if item:
                    out.append(item)
        except Exception:
            continue
    return out[:max_elements]


def snapshot(max_elements: int = _MAX_ELEMENTS) -> list[dict]:
    """Return a fresh UIA element list and cache it for element-id actions."""
    items = _walk(max_elements)
    with _lock:
        _snapshot.clear()
        for item in items:
            _snapshot[item["id"]] = item
    return items


def get_element(element_id: str) -> Optional[dict]:
    with _lock:
        return dict(_snapshot.get(element_id or "", {}))


def find_by_name(name: str, max_elements: int = _MAX_ELEMENTS) -> Optional[dict]:
    """Deterministic exact-then-substring match on UIA element name."""
    needle = str(name or "").strip().casefold()
    if not needle:
        return None
    items = snapshot(max_elements)
    for item in items:
        if item["name"].casefold() == needle:
            return item
    for item in items:
        if needle in item["name"].casefold():
            return item
    return None


def element_from_point(x: int, y: int) -> Optional[dict]:
    """UIA element at a screen coordinate (used to validate visual coords)."""
    if not available():
        return None
    try:
        from pywinauto import Desktop
        el = Desktop(backend="uia").from_point(x, y)
        return _describe(el, 0)
    except Exception:
        return None


def verify_element(element_id: str, fresh: Optional[list[dict]] = None
                   ) -> Optional[dict]:
    """Re-read the tree and confirm the element identity is unchanged.

    Returns the fresh element dict (with current center) when name, control
    type and rectangle all still match; otherwise None.
    """
    cached = get_element(element_id)
    if cached is None:
        return None
    items = fresh if fresh is not None else snapshot()
    for item in items:
        if (item["id"] == element_id
                and item["name"] == cached["name"]
                and item["control_type"] == cached["control_type"]
                and item["rect"] == cached["rect"]):
            return item
    return None
