"""
core/secure_config.py - read_config() compatibility for Mark LVI fork plugins.

Fifty-odd plugins ported from the Mark LVI fork
(lucbruna/Jarvis-Mark-LVI-Atualizado) read their API tokens through
``from core.secure_config import read_config`` and expect the fork's
whole-config dict (``spotify_client_id``, telegram keys, ...). The fork
backed that with a DPAPI-encrypted envelope file; LVIII stores the same
settings in config/api_keys.json through memory.config_manager, so this
shim answers read_config() from LVIII's own store instead of a second
encrypted file with a different schema:

* top-level keys are returned as-is (the fork's schema), and
* plugin_config namespaces (what the LVIII settings UI writes) are
  flattened underneath - a settings-UI value fills a key the file does
  not set, but a top-level key always wins.

So a token works whether it was hand-written into api_keys.json (fork
style) or typed into a plugin's settings form (LVIII style), and the ~53
plugins that previously died on ``No module named 'core.secure_config'``
read their configuration again. write_config() merges top-level keys back
through update_config() - it never rewrites the whole file, so no LVIII
setting can be clobbered by a plugin's read-modify-write.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional


class ConfigCryptoError(RuntimeError):
    """Kept for API compatibility with the fork's secure_config module."""


def read_config(path: Optional[Path | str] = None) -> dict:
    """The full configuration dict fork-era plugins expect.

    With no path: LVIII's own config (see module docstring for the merge).
    With a path: that JSON file's contents ({} when unreadable), matching
    the fork's signature for callers that pass an explicit file.
    """
    if path is not None:
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}
    try:
        from memory.config_manager import load_api_keys
        cfg = load_api_keys() or {}
    except Exception:
        return {}
    out: dict = {}
    pc = cfg.get("plugin_config")
    if isinstance(pc, dict):
        for ns in sorted(pc):
            vals = pc[ns]
            if isinstance(vals, dict):
                for k, v in vals.items():
                    out.setdefault(k, v)
    out.update(cfg)          # top-level keys win; plugin_config stays nested too
    return out


def write_config(data: dict, path: Optional[Path | str] = None) -> None:
    """Persist top-level keys. With no path they merge into LVIII's config
    via update_config(); the nested plugin_config block is never written
    from here, so a plugin cannot clobber other plugins' settings."""
    if not isinstance(data, dict):
        return
    if path is not None:
        Path(path).write_text(json.dumps(data, indent=2, ensure_ascii=False),
                              encoding="utf-8")
        return
    try:
        from memory.config_manager import update_config
        update_config(**{k: v for k, v in data.items() if k != "plugin_config"})
    except Exception:
        pass
