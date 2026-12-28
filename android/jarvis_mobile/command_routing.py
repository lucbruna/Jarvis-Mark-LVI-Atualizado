"""Routing decisions for commands entered on the independent Android node."""

UNHANDLED_LOCAL_PREFIX = "Esse comando ainda não está disponível"


def should_route_unhandled_to_desktop(local_message: str, desktop_connected: bool) -> bool:
    """Prefer the paired PC over chat-only AI for commands the mobile core cannot run."""
    return bool(desktop_connected) and str(local_message or "").startswith(
        UNHANDLED_LOCAL_PREFIX
    )
