"""Runtime construction for ordered, independent LLM fallback profiles.

Kept separate from the GUI/session loop so configuration merging, validation,
priority and failure handling can be tested without opening a real provider.
"""
from __future__ import annotations


def build_fallback_providers(*, primary_id, primary_config, profiles,
                             get_provider_config, registry, log=None):
    """Build usable fallback instances in profile priority order.

    Profile values override shared provider settings. Invalid/unavailable
    profiles are skipped without logging exception messages, which may contain
    endpoint or credential material.
    """
    write_log = log or (lambda message: None)
    fallbacks = []
    for profile in profiles or ():
        if not isinstance(profile, dict):
            continue
        provider_id = str(profile.get("provider_id") or "").strip()
        profile_name = str(profile.get("name") or provider_id).strip()
        if not provider_id:
            continue

        config = dict(get_provider_config(provider_id) or {})
        overrides = profile.get("config")
        if isinstance(overrides, dict):
            config.update(overrides)

        # The same provider may be used more than once when its endpoint/model
        # differs. Skip only a configuration identical to the primary.
        if provider_id == primary_id and config == (primary_config or {}):
            continue

        missing = registry.missing_fields(provider_id, config)
        if missing:
            write_log(
                f"SYS: backup {profile_name} skipped; missing: {', '.join(missing)}"
            )
            continue
        try:
            build_config = dict(config)
            build_config["log"] = write_log
            fallbacks.append(registry.build(provider_id, build_config))
        except Exception as exc:
            # Provider exceptions can echo request headers or API keys.
            write_log(
                f"SYS: backup {profile_name} unavailable ({type(exc).__name__})"
            )
    return fallbacks
