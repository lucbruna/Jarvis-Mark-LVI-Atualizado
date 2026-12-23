"""TLS helpers for packaged Gemini Live clients.

Use the operating system trust store instead of relying on a certifi bundle
path that may not exist after Nuitka onefile extraction on Windows.
"""
import ssl


def build_genai_http_options(api_version: str) -> dict:
    """Build Gemini HTTP options with an explicit OS-backed TLS context.

    Passing the context explicitly prevents google-genai from resolving
    certifi.where() to an external/missing file in a frozen onefile build.
    The same context is accepted by httpx, aiohttp, and websockets.
    """
    if not isinstance(api_version, str) or not api_version.strip():
        raise ValueError("api_version must be a non-empty string")

    context = ssl.create_default_context()
    return {
        "api_version": api_version,
        "client_args": {"verify": context},
        "async_client_args": {
            "verify": context,
            "ssl": context,
        },
    }
