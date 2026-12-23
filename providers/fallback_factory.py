"""Build ordered LLM fallback instances from saved profile configuration.

This module keeps profile resolution independent from the GUI and makes the
runtime's inheritance, validation and failure handling directly testable.
"""
from __future__ import annotations


def build_fallback_providers(
    *,
    profiles,
    primary_id: str,
    primary_config: dict,
    get_provider_config,
    registry,
    log=None,
):
    """Build valid fallback instances in profile priority order.

    Profile values override the shared provider configuration. An exact
    duplicate of the primary configuration is skipped, but another endpoint
    or model for the same provider remains eligible.
    """
    emit = log or (lambda message: None)
    built = []
    for profile in profiles or ():
        if not isinstance(profile, dict):
            continue
        fallback_id = str(profile.get("provider_id") or "").strip()
        if not fallback_id:
            continue
        fallback_name = str(profile.get("name") or fallback_id)
        fallback_config = dict(get_provider_config(fallback_id) or {})
        overrides = profile.get("config")
        if isinstance(overrides, dict):
            fallback_config.update(overrides)

        if fallback_id == primary_id and fallback_config == (primary_config or {}):
            emit(f"SYS: backup {fallback_name} skipped; identical to primary")
            continue

        missing = registry.missing_fields(fallback_id, fallback_config)
        if missing:
            emit(
                f"SYS: backup {fallback_name} skipped; "
                f"missing: {', '.join(str(field) for field in missing)}"
            )
            continue

        try:
            provider_config = dict(fallback_config)
            provider_config["log"] = emit
            built.append(registry.build(fallback_id, provider_config))
        except Exception as exc:
            # Provider exceptions can contain request URLs or credentials.
            # Log only the exception class; never echo its message.
            emit(
                f"SYS: backup {fallback_name} unavailable "
                f"({type(exc).__name__})"
            )
    return built
