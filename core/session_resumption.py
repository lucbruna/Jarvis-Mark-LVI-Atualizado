"""Safe classification of Gemini Live session-resumption failures."""


def is_resumption_rejection(error: BaseException) -> bool:
    """Return True only when an error explicitly points to a rejected resume handle.

    INVALID_ARGUMENT and NOT_FOUND are also used for unrelated API/configuration
    failures. Treating either code alone as a bad handle silently discarded the
    conversation and hid the real error.
    """
    message = str(error).casefold()
    markers = (
        "resumption handle",
        "resume handle",
        "session handle",
        "resumption token",
        "resume token",
        "session resumption",
        "session is not resumable",
    )
    return any(marker in message for marker in markers)
