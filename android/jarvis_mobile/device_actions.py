from __future__ import annotations

import re
import unicodedata


class AndroidDeviceActions:
    """Small allowlisted Android action layer; no shell or arbitrary intents."""

    APP_ALIASES = {
        "whatsapp": ("whatsapp",),
        "youtube": ("youtube",),
        "chrome": ("chrome", "navegador"),
        "navegador": ("chrome", "navegador"),
        "configuracoes": ("configuracoes", "settings"),
        "camera": ("camera",),
        "telefone": ("telefone", "phone"),
        "mensagens": ("mensagens", "messages"),
    }

    SETTINGS = {
        "wifi": "wifi",
        "bluetooth": "bluetooth",
        "tela": "display",
        "display": "display",
        "som": "sound",
        "bateria": "battery",
    }

    @staticmethod
    def _fold(value: str) -> str:
        decomposed = unicodedata.normalize("NFKD", str(value or "").casefold())
        return "".join(char for char in decomposed if not unicodedata.combining(char))

    def __init__(self, android=None):
        # Injectable adapter keeps command parsing testable outside Android.
        self._android = android

    def _adapter(self):
        if self._android is not None:
            return self._android
        try:
            from jnius import autoclass
            activity = autoclass("org.kivy.android.PythonActivity").mActivity
            self._android = _AndroidAdapter(activity, autoclass)
            return self._android
        except Exception:
            return None

    def handle(self, command: str) -> str | None:
        text = " ".join(str(command or "").strip().split())
        normalized = self._fold(text)

        if normalized in {"nivel da bateria", "porcentagem da bateria", "status da bateria", "como esta a bateria"}:
            adapter = self._adapter()
            if adapter is None:
                return "A consulta de bateria só está disponível no aplicativo Android."
            try:
                level, scale = adapter.battery()
                if scale <= 0 or level < 0:
                    return "Não consegui consultar o nível da bateria."
                return f"A bateria está em {round(level * 100 / scale)} por cento."
            except Exception:
                return "Não consegui consultar o nível da bateria neste aparelho."

        settings_match = re.match(
            r"^(?:abrir|abra|mostrar|mostre) (?:as? )?configuracoes(?: de)? (wifi|bluetooth|tela|display|som|bateria)$",
            normalized,
        )
        if settings_match:
            target = self.SETTINGS[settings_match.group(1)]
            adapter = self._adapter()
            if adapter is None:
                return "Esse painel de configuração só pode ser aberto no Android."
            try:
                adapter.open_settings(target)
                return f"Abri as configurações de {settings_match.group(1)}."
            except Exception:
                return "O Android não permitiu abrir esse painel de configuração."

        app_match = re.match(
            r"^(?:abrir|abra|iniciar|inicie) (?:o aplicativo |o app |aplicativo |app |o |a )?(.+)$",
            normalized,
        )
        if app_match:
            requested = app_match.group(1).strip()
            if requested not in self.APP_ALIASES:
                return None
            adapter = self._adapter()
            if adapter is None:
                return "A abertura de aplicativos só está disponível no Android."
            try:
                if adapter.launch_app(self.APP_ALIASES[requested]):
                    display_names = {"chrome": "Chrome", "navegador": "navegador", "camera": "câmera", "configuracoes": "configurações"}
                return f"Abri {display_names.get(requested, requested)}."
                return f"Não encontrei {requested} instalado neste aparelho."
            except Exception:
                return f"Não consegui abrir {requested} neste aparelho."
        return None


class _AndroidAdapter:
    def __init__(self, activity, autoclass):
        self.activity = activity
        self.autoclass = autoclass

    def battery(self):
        IntentFilter = self.autoclass("android.content.IntentFilter")
        Intent = self.autoclass("android.content.Intent")
        intent = self.activity.registerReceiver(
            None, IntentFilter(Intent.ACTION_BATTERY_CHANGED)
        )
        if intent is None:
            return -1, 0
        return (
            int(intent.getIntExtra("level", -1)),
            int(intent.getIntExtra("scale", 0)),
        )

    def open_settings(self, target):
        Settings = self.autoclass("android.provider.Settings")
        Intent = self.autoclass("android.content.Intent")
        actions = {
            "wifi": Settings.ACTION_WIFI_SETTINGS,
            "bluetooth": Settings.ACTION_BLUETOOTH_SETTINGS,
            "display": Settings.ACTION_DISPLAY_SETTINGS,
            "sound": Settings.ACTION_SOUND_SETTINGS,
            "battery": Settings.ACTION_BATTERY_SAVER_SETTINGS,
        }
        self.activity.startActivity(Intent(actions[target]))

    def launch_app(self, aliases):
        pm = self.activity.getPackageManager()
        applications = pm.getInstalledApplications(0)
        for app in applications:
            label = str(app.loadLabel(pm)).casefold()
            package = str(app.packageName).casefold()
            if any(alias in label or alias in package for alias in aliases):
                launch_intent = pm.getLaunchIntentForPackage(str(app.packageName))
                if launch_intent is not None:
                    self.activity.startActivity(launch_intent)
                    return True
        return False
