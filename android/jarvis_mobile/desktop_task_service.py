from __future__ import annotations


class AndroidDesktopTaskService:
    """Short-lived Android foreground service for an active desktop command."""

    def __init__(self):
        self._context = None
        self._service = None
        self._active = False

    def _load(self):
        if self._service is not None:
            return True
        try:
            from jnius import autoclass

            self._context = autoclass("org.kivy.android.PythonActivity").mActivity
            self._service = autoclass(
                "com.lucbruna.jarvismobile.DesktopCommandService"
            )
            return True
        except Exception:
            return False

    def start(self) -> bool:
        if self._active:
            return True
        if not self._load():
            return False
        try:
            self._active = bool(self._service.start(self._context))
        except Exception as exc:
            print(f"[Jarvis Mobile] foreground service start failed: {exc}")
            self._active = False
        return self._active

    def stop(self) -> None:
        if not self._active:
            return
        try:
            if self._load():
                self._service.stop(self._context)
        except Exception as exc:
            print(f"[Jarvis Mobile] foreground service stop failed: {exc}")
        finally:
            self._active = False
