from __future__ import annotations

import json
import math
import os
import re
import threading
import time
import traceback
from kivy.app import App
from kivy.clock import Clock
from kivy.core.window import Window
from kivy.graphics import Color, Ellipse, Line, Rectangle, RoundedRectangle
from kivy.metrics import dp
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.button import Button
from kivy.uix.label import Label
from kivy.uix.gridlayout import GridLayout
from kivy.uix.scrollview import ScrollView
from kivy.uix.textinput import TextInput
from kivy.uix.widget import Widget
from kivy.uix.popup import Popup
from kivy.uix.spinner import Spinner

from jarvis_mobile.engine import MobileEngine
from jarvis_mobile.voice import AndroidVoice
from jarvis_mobile.notifications import AndroidReminderScheduler
from jarvis_mobile.command_notifications import AndroidCommandNotifier
from jarvis_mobile.desktop_task_service import AndroidDesktopTaskService
from jarvis_mobile.online import OnlineAssistant, OnlineAssistantError
from jarvis_mobile.desktop_link import DesktopLink, DesktopLinkError
from jarvis_mobile.lumen_renderer import LumenFieldGPU as LumenField


class GlassPanel(BoxLayout):
    """Painel translúcido com borda luminosa e profundidade simulada."""
    def __init__(self, tint=(0.025, 0.10, 0.16, 0.66), **kwargs):
        super().__init__(**kwargs)
        self.tint = tint
        with self.canvas.before:
            Color(0.02, 0.72, 1.0, 0.055)
            self._glow = RoundedRectangle(pos=self.pos, size=self.size, radius=[dp(18)])
            Color(*self.tint)
            self._surface = RoundedRectangle(pos=self.pos, size=self.size, radius=[dp(16)])
            Color(0.20, 0.82, 1.0, 0.34)
            self._edge = Line(rounded_rectangle=(self.x, self.y, self.width, self.height, dp(16)), width=0.8)
            Color(0.55, 0.94, 1.0, 0.18)
            self._sheen = Line(points=[self.x + dp(14), self.top - dp(2),
                                       self.right - dp(14), self.top - dp(2)], width=1)
        self.bind(pos=self._sync, size=self._sync)

    def _sync(self, *_):
        self._glow.pos = (self.x - dp(2), self.y - dp(2))
        self._glow.size = (self.width + dp(4), self.height + dp(4))
        self._surface.pos, self._surface.size = self.pos, self.size
        self._edge.rounded_rectangle = (self.x, self.y, self.width, self.height, dp(16))
        self._sheen.points = [self.x + dp(14), self.top - dp(2),
                              self.right - dp(14), self.top - dp(2)]


class GlassButton(Button):
    """Botão de vidro fumê; mantém o evento on_release padrão do Kivy."""
    def __init__(self, accent=(0.10, 0.78, 1.0), **kwargs):
        kwargs.setdefault("background_normal", "")
        kwargs.setdefault("background_down", "")
        kwargs.setdefault("background_color", (0, 0, 0, 0))
        kwargs.setdefault("color", (0.82, 0.96, 1, 1))
        self.accent = accent
        super().__init__(**kwargs)
        with self.canvas.before:
            Color(0.02, 0.12, 0.19, 0.72)
            self._glass = RoundedRectangle(pos=self.pos, size=self.size, radius=[dp(13)])
            Color(*accent, 0.58)
            self._stroke = Line(rounded_rectangle=(self.x, self.y, self.width, self.height, dp(13)), width=0.9)
        self.bind(pos=self._sync_glass, size=self._sync_glass, state=self._state_glass)

    def _sync_glass(self, *_):
        self._glass.pos, self._glass.size = self.pos, self.size
        self._stroke.rounded_rectangle = (self.x, self.y, self.width, self.height, dp(13))

    def _state_glass(self, *_):
        self.opacity = 0.72 if self.state == "down" else 1.0


class JarvisMobileApp(App):
    title = "JARVIS MOBILE"

    def build(self):
        self.engine = MobileEngine(self.user_data_dir)
        self.online_assistant = None
        self.online_endpoint = OnlineAssistant.DEFAULT_ENDPOINT
        self.online_model = "gpt-4o-mini"
        self.online_provider = "OpenAI"
        self.online_profiles = {}
        self.online_history = []
        self.online_busy = False
        self.online_generation = 0
        self.desktop_link = None
        _saved_desktop = self._load_desktop_state()
        self.desktop_url = _saved_desktop.get("base_url", "") if _saved_desktop else ""
        self._has_saved_desktop = _saved_desktop is not None
        self._desktop_restore_lock = threading.Lock()

        try:
            import faulthandler as _fh
            self._faulthandler_file = open(
                os.path.join(self.user_data_dir, "faulthandler.txt"),
                "a", encoding="utf-8")
            _fh.enable(file=self._faulthandler_file)
        except Exception:
            pass
        self.desktop_busy = False
        self.reminder_scheduler = AndroidReminderScheduler(
            on_status=lambda value: Clock.schedule_once(lambda _dt: self._status(value), 0)
        )
        self.command_notifier = AndroidCommandNotifier(
            on_status=lambda value: Clock.schedule_once(lambda _dt: self._status(value), 0)
        )
        self.desktop_task_service = AndroidDesktopTaskService()
        self.voice = AndroidVoice(
            on_text=lambda value: Clock.schedule_once(lambda _dt: self._on_voice(value), 0),
            on_status=lambda value: Clock.schedule_once(lambda _dt: self._status(value), 0),
            on_partial=lambda value: Clock.schedule_once(
                lambda _dt: setattr(self.entry, "text", value)
                if hasattr(self, "entry") else None, 0),
        )

        root = BoxLayout(orientation="vertical", padding=(dp(14), dp(10)), spacing=dp(8))
        with root.canvas.before:
            Color(0.006, 0.014, 0.030, 1)
            self._bg = Rectangle(pos=root.pos, size=root.size)
            Color(0.025, 0.34, 0.48, 0.10)
            self._ambient = Ellipse(pos=(0, 0), size=(dp(360), dp(360)))
        root.bind(pos=self._sync_bg, size=self._sync_bg)

        header = BoxLayout(size_hint_y=None, height=dp(54), spacing=dp(8))
        brand = BoxLayout(orientation="vertical", spacing=dp(1))
        brand.add_widget(Label(text="[b]J.A.R.V.I.S[/b]", markup=True, font_size="23sp",
            color=(0.78, 0.96, 1, 1), halign="left", valign="middle"))
        brand.add_widget(Label(text="[color=4edfff]PERSONAL INTELLIGENCE  /  MOBILE NODE[/color]",
            markup=True, font_size="8sp", halign="left"))
        header.add_widget(brand)
        header.add_widget(Widget())
        self.online_button = GlassButton(text="AI", size_hint=(None, 1), width=dp(48),
            font_size="12sp", accent=(0.40, 0.78, 1.0))
        self.online_button.bind(on_release=lambda *_: self._open_online_settings())
        self.pc_button = GlassButton(text="PC", size_hint=(None, 1), width=dp(48),
            font_size="12sp", accent=(0.15, 0.90, 0.95))
        self.pc_button.bind(on_release=lambda *_: self._open_desktop_settings())
        header.add_widget(self.online_button)
        header.add_widget(self.pc_button)
        root.add_widget(header)

        telemetry = GlassPanel(orientation="horizontal", size_hint_y=None, height=dp(38),
            padding=(dp(12), dp(5)), spacing=dp(5))
        self.status = Label(text="[color=5bf0c8]•[/color] CORE ONLINE", markup=True,
            color=(0.65, 0.88, 0.96, 1), font_size="9sp", halign="left")
        telemetry.add_widget(self.status)
        telemetry.add_widget(Label(text="[color=55a9c7]LOCAL / OFFLINE[/color]",
            markup=True, font_size="8sp", size_hint_x=None, width=dp(104)))
        root.add_widget(telemetry)

        body = BoxLayout(orientation="vertical", spacing=dp(10), size_hint_y=None)
        body.bind(minimum_height=body.setter("height"))

        stage = GlassPanel(orientation="vertical", size_hint_y=None, height=dp(326),
            padding=(dp(10), dp(8)), spacing=dp(2),
            tint=(0.018, 0.075, 0.12, 0.52))
        stage.add_widget(Label(text="[color=53e5ff]LUMEN  /  GPU FIELD ENGINE[/color]   "
            "[color=78a9bd]//[/color]   [color=9bc5d6]NEURAL INTERFACE[/color]",
            markup=True, size_hint_y=None, height=dp(24), font_size="9sp"))
        self.reactor_core = LumenField(size_hint=(1, 1))
        stage.add_widget(self.reactor_core)
        stage.add_widget(Label(text="[b][color=d6f8ff]J.A.R.V.I.S[/color][/b]   "
            "[color=53cce9]REAL-TIME SHADER  /  DEPTH FIELD[/color]",
            markup=True, size_hint_y=None, height=dp(22), font_size="9sp"))
        body.add_widget(stage)

        readout = GlassPanel(orientation="vertical", size_hint_y=None, height=dp(112),
            padding=(dp(12), dp(8)), spacing=dp(4))
        readout.add_widget(Label(text="[color=54ddff]MISSION FEED   /   ÚLTIMA ATIVIDADE[/color]",
            markup=True, size_hint_y=None, height=dp(19), font_size="9sp", halign="left"))
        self.command_label = Label(text="[color=78c4d8]Aguardando instruções.[/color]",
            markup=True, size_hint_y=None, height=dp(25), font_size="10sp",
            halign="left", valign="middle")
        self.command_label.bind(width=lambda obj, value: setattr(
            obj, "text_size", (max(0, value-dp(4)), None)))
        self.command_label.bind(texture_size=lambda obj, value: setattr(
            obj, "height", max(dp(25), value[1]+dp(3))))
        self.response_label = Label(
            text="Núcleo móvel independente. PC permanece como nó opcional.",
            size_hint_y=None, height=dp(42), font_size="11sp",
            color=(0.82, 0.91, 0.96, 1), halign="left", valign="top")
        self.response_label.bind(width=lambda obj, value: setattr(
            obj, "text_size", (max(0, value-dp(4)), None)))
        self.response_label.bind(texture_size=lambda obj, value: setattr(
            obj, "height", max(dp(38), value[1]+dp(4))))
        def resize_readout(*_):
            readout.height = dp(42) + self.command_label.height + self.response_label.height
        self.command_label.bind(height=resize_readout)
        self.response_label.bind(height=resize_readout)
        readout.add_widget(self.command_label)
        readout.add_widget(self.response_label)
        body.add_widget(readout)

        body.add_widget(Label(text="[color=59dff7]SYSTEM MODULES[/color]   "
            "[color=5b8399]//  LOCAL CONTROL[/color]", markup=True,
            size_hint_y=None, height=dp(20), font_size="9sp", halign="left"))
        modules = GridLayout(cols=2, spacing=dp(9), size_hint_y=None,
            row_default_height=dp(72), row_force_default=True)
        modules.bind(minimum_height=modules.setter("height"))
        def module_button(index, title, detail, command, accent):
            button = GlassButton(
                text=f"[color=54dfff]{index}[/color]   [b]{title}[/b]\n"
                     f"[size=9sp][color=91b7c7]{detail}[/color][/size]",
                markup=True, halign="left", valign="middle", font_size="11sp",
                accent=accent)
            button.bind(size=lambda obj, value: setattr(
                obj, "text_size", (value[0]-dp(18), value[1]-dp(8))))
            button.bind(on_release=lambda *_: self._quick_command(command))
            return button
        modules.add_widget(module_button("01", "TAREFAS", "TASK MATRIX / OFFLINE",
            "listar tarefas", (0.12, 0.84, 1.0)))
        modules.add_widget(module_button("02", "LEMBRETES", "TEMPORAL / ALERTS",
            "listar lembretes", (0.16, 0.96, 0.78)))
        modules.add_widget(module_button("03", "MEMÓRIA", "LOCAL KNOWLEDGE",
            "minha memória", (0.55, 0.64, 1.0)))
        modules.add_widget(module_button("04", "SISTEMA", "COMMAND DIRECTORY",
            "ajuda", (0.18, 0.78, 0.92)))
        body.add_widget(modules)

        scroll = ScrollView(size_hint=(1, 1), do_scroll_x=False,
            bar_width=dp(2), scroll_type=["bars", "content"])
        scroll.add_widget(body)
        root.add_widget(scroll)

        command_deck = GlassPanel(orientation="vertical", size_hint_y=None,
            height=dp(108), padding=(dp(9), dp(8)), spacing=dp(7),
            tint=(0.02, 0.085, 0.13, 0.88))
        self.entry = TextInput(hint_text="Transmitir comando ao JARVIS...",
            multiline=False, size_hint_y=None, height=dp(44), font_size="14sp",
            background_normal="", background_active="",
            background_color=(0.02, 0.075, 0.12, 0.88),
            foreground_color=(0.91, 0.98, 1, 1),
            hint_text_color=(0.39, 0.61, 0.72, 1),
            cursor_color=(0.28, 0.88, 1, 1), padding=(dp(12), dp(11)),
            text_validate_unfocus=False, write_tab=False)
        self.entry.bind(on_text_validate=lambda *_: self._send())
        command_deck.add_widget(self.entry)
        controls = BoxLayout(size_hint_y=None, height=dp(42), spacing=dp(8))
        self.voice_button = GlassButton(text="VOZ", font_size="11sp",
            accent=(0.15, 0.96, 0.75))
        self.voice_button.bind(on_release=lambda *_: self._activate_voice())
        execute = GlassButton(text="EXECUTAR  ›", font_size="11sp",
            accent=(0.12, 0.78, 1.0))
        execute.bind(on_release=lambda *_: self._send())
        controls.add_widget(self.voice_button)
        controls.add_widget(execute)
        command_deck.add_widget(controls)
        root.add_widget(command_deck)
        root.add_widget(Label(text="[color=4c8199]ANDROID AUTONOMOUS NODE   •   PC OPTIONAL[/color]",
            markup=True, size_hint_y=None, height=dp(13), font_size="8sp"))
        return root

    def on_start(self):
        # Ask for notification consent only after the Android activity has started.
        reminders = self.engine.all_reminders()
        self.reminder_scheduler.sync(reminders)
        # ReminderScheduler requests the same permission when reminders exist.
        # Avoid racing two Android permission dialogs during startup.
        if not reminders:
            self.command_notifier.prepare()
        # Fixed sync: a previously paired PC reconnects lazily on the first
        # desktop-routed command (inside that send's worker thread). No
        # startup network thread: one racing the UI/voice path on startup
        # closed the app on this build, while the same restore inside the
        # send worker (the pattern pairing already used) was stable.

        # Diagnostic: surface the previous run's last breadcrumb / crash.
        try:
            _diag = ""
            _p = self._crash_log_path()
            if os.path.exists(_p):
                with open(_p, encoding="utf-8", errors="replace") as _fh:
                    _diag = _fh.read()
            _fh_path = os.path.join(self.user_data_dir, "faulthandler.txt")
            if os.path.exists(_fh_path):
                with open(_fh_path, encoding="utf-8", errors="replace") as _fh:
                    _fh_txt = _fh.read()
                if _fh_txt.strip():
                    _diag += "\n--- faulthandler ---\n" + _fh_txt[-1500:]
            if _diag.strip():
                _title = "Registro do erro anterior" if "EXC " in _diag else "Último registro do envio"
                _tail = "\n".join(_diag.strip().splitlines()[-10:])
                Clock.schedule_once(
                    lambda _dt, _t=_tail, _ti=_title: self._append_exchange(
                        _ti, _t[:1200]), 0)
        except Exception:
            pass

    def on_pause(self):
        # Voice capture and speech output are foreground-only; never keep the
        # microphone open after the user leaves the Jarvis screen.
        self.command_notifier.set_foreground(False)
        self.voice.pause()
        self.reactor_core.pause_animation()
        return True

    def on_resume(self):
        # Recreate the recognizer lazily on the next explicit VOZ tap.
        self.command_notifier.set_foreground(True)
        self.voice.resume()
        self.reactor_core.resume_animation()
        self._status("NÚCLEO LOCAL RETOMADO")

    def _sync_bg(self, widget, _value):
        # Use a rectangle so the background covers the complete responsive layout.
        self._bg.pos = widget.pos
        self._bg.size = widget.size

    def _status(self, value):
        self.status.text = "• " + value
        if any(word in value.upper() for word in ("CONSULTANDO", "PROCESSANDO", "PAREANDO", "ENVIANDO")):
            self.reactor_core.set_mode("THINKING")
        elif any(word in value.upper() for word in ("ESCUTANDO", "OUVINDO", "MICROFONE")):
            self.reactor_core.set_mode("LISTENING")
        elif any(word in value.upper() for word in ("ERRO", "INDISPONÍVEL", "FALHA", "RECUSADA")):
            self.reactor_core.set_mode("ALERT")
        elif any(word in value.upper() for word in ("PRONTA", "ATIVO", "CONECTADO")):
            self.reactor_core.set_mode("STANDBY")

    def _activate_voice(self):
        self.reactor_core.set_mode("LISTENING")
        self._status("ESCUTANDO COMANDO DE VOZ")
        self.voice.listen()

    def _on_voice_inner(self, value):
        self._log_step(f"_on_voice {str(value)[:60]!r}")
        text = str(value or "").strip()
        if not text:
            self._status("NENHUMA FALA DETECTADA")
            return
        self.reactor_core.set_mode("THINKING")
        self.entry.text = text
        self._send()

    def _append_exchange(self, command, answer):
        # A console presents the latest operation, not a generic chat transcript.
        self.command_label.text = f"[b][color=67dfff]COMANDO  /  {command}[/color][/b]"
        self.response_label.text = str(answer)

    def _quick_command(self, command):
        try:
            self._quick_command_inner(command)
        except Exception as exc:
            self._report_crash("_quick_command", exc)

    def _quick_command_inner(self, command):
        self.reactor_core.set_mode("THINKING")
        result = self.engine.handle(command)
        self._log_step(f"engine -> unavailable={getattr(result, 'unavailable', '?')}")
        self.reminder_scheduler.sync(self.engine.all_reminders())
        self._append_exchange(command, result.message)
        self.voice.speak(result.message)
        Clock.schedule_once(lambda _dt: self.reactor_core.set_mode("STANDBY"), 2.5)

    def _open_online_settings(self):
        previous_softinput_mode = Window.softinput_mode
        Window.softinput_mode = "below_target"
        providers = {
            "Gemini": ("https://generativelanguage.googleapis.com/v1beta/openai/chat/completions", "gemini-2.5-flash"),
            "OpenAI": ("https://api.openai.com/v1/chat/completions", "gpt-4o-mini"),
            "OpenRouter": ("https://openrouter.ai/api/v1/chat/completions", "openai/gpt-4o-mini"),
            "Groq": ("https://api.groq.com/openai/v1/chat/completions", "llama-3.3-70b-versatile"),
            "DeepSeek": ("https://api.deepseek.com/chat/completions", "deepseek-chat"),
            "Personalizado": (self.online_endpoint, self.online_model),
        }
        form = BoxLayout(orientation="vertical", padding=dp(12), spacing=dp(7),
                         size_hint_y=None)
        form.bind(minimum_height=form.setter("height"))
        form.add_widget(Label(text="[b][color=45e7ff]J.A.R.V.I.S  /  AI MATRIX[/color][/b]",
            markup=True, size_hint_y=None, height=dp(32), font_size="16sp"))
        form.add_widget(Label(text="[color=8ab9ca]SELECIONE O PROVEDOR E GERENCIE SUAS CHAVES[/color]",
            markup=True, size_hint_y=None, height=dp(22), font_size="9sp"))
        provider = Spinner(text=self.online_provider if self.online_provider in providers else "Gemini",
            values=tuple(providers.keys()), size_hint_y=None, height=dp(46))
        endpoint = TextInput(text=self.online_endpoint, multiline=False, size_hint_y=None,
            height=dp(44), font_size="13sp", hint_text="Endpoint HTTPS")
        model = TextInput(text=self.online_model, multiline=False, size_hint_y=None,
            height=dp(44), font_size="13sp", hint_text="Modelo")
        api_key = TextInput(text="", multiline=False, password=True, size_hint_y=None,
            height=dp(48), font_size="14sp", hint_text="Cole sua chave API")
        saved = Spinner(text="CHAVES DESTA SESSÃO", values=(), size_hint_y=None, height=dp(42))
        def provider_changed(_obj, value):
            url, model_name = providers.get(value, providers["Gemini"])
            endpoint.text, model.text = url, model_name
            profiles = self.online_profiles.get(value, {})
            saved.values = tuple(profiles.keys())
            saved.text = "CHAVES DESTA SESSÃO"
        provider.bind(text=provider_changed)
        def select_saved(_obj, value):
            profile = self.online_profiles.get(provider.text, {}).get(value)
            if profile:
                endpoint.text, model.text, api_key.text = profile
        saved.bind(text=select_saved)
        for caption, widget in (("PROVEDOR", provider), ("ENDPOINT HTTPS", endpoint),
                                ("MODELO", model), ("CHAVE API", api_key),
                                ("PERFIS SALVOS NA SESSÃO", saved)):
            form.add_widget(Label(text=f"[color=54c9e8]{caption}[/color]", markup=True,
                size_hint_y=None, height=dp(18), font_size="9sp", halign="left"))
            form.add_widget(widget)
        form.add_widget(Label(text="Cadastre várias chaves por provedor e alterne entre elas. "
            "As credenciais ficam somente na memória desta sessão.",
            size_hint_y=None, height=dp(42), font_size="9sp", color=(0.65, 0.8, 0.88, 1)))
        scroll = ScrollView(size_hint=(1, 1), do_scroll_x=False, bar_width=dp(3),
                            scroll_type=["bars", "content"])
        scroll.add_widget(form)
        content = BoxLayout(orientation="vertical", spacing=dp(7), padding=dp(4))
        content.add_widget(scroll)
        buttons = BoxLayout(size_hint_y=None, height=dp(46), spacing=dp(7))
        cancel = Button(text="FECHAR")
        save_key = Button(text="＋ SALVAR CHAVE")
        activate = Button(text="CONECTAR", background_color=(0.02, 0.42, 0.68, 1))
        buttons.add_widget(cancel); buttons.add_widget(save_key); buttons.add_widget(activate)
        content.add_widget(buttons)
        popup = Popup(title="JARVIS / MULTI-IA", content=content, size_hint=(0.96, 0.9),
                      auto_dismiss=False)
        popup.bind(on_dismiss=lambda *_: setattr(Window, "softinput_mode", previous_softinput_mode))
        cancel.bind(on_release=lambda *_: popup.dismiss())
        def save_profile(*_):
            key = api_key.text.strip()
            if not key:
                self._status("INFORME UMA CHAVE API ANTES DE SALVAR")
                return
            profiles = self.online_profiles.setdefault(provider.text, {})
            name = f"CHAVE {len(profiles) + 1}"
            profiles[name] = (endpoint.text.strip(), model.text.strip(), key)
            saved.values = tuple(profiles.keys())
            saved.text = name
            api_key.text = ""
            self._status(f"{provider.text.upper()} • {name} SALVA NA SESSÃO")
        save_key.bind(on_release=save_profile)
        def activate_online(*_):
            key = api_key.text.strip()
            endpoint_value, model_value = endpoint.text.strip(), model.text.strip()
            if not key and saved.text in self.online_profiles.get(provider.text, {}):
                endpoint_value, model_value, key = self.online_profiles[provider.text][saved.text]
            try:
                assistant = OnlineAssistant(endpoint_value, model_value, key)
            except OnlineAssistantError as exc:
                self._status(str(exc).upper())
                return
            previous = self.online_assistant
            self.online_generation += 1
            self.online_busy = False
            if previous is not None:
                previous.close()
            self.online_assistant = assistant
            self.online_endpoint, self.online_model = endpoint_value, model_value
            self.online_provider = provider.text
            self.online_history.clear()
            api_key.text = ""
            self.online_button.text = "IA •"
            popup.dismiss()
            self._status(f"{provider.text.upper()} ONLINE • HUD HOLOGRÁFICO PRESERVADO")
        activate.bind(on_release=activate_online)
        popup.open()

    # ── fixed sync: persisted desktop pairing ─────────────────────────────
    # Saved in the app-private user_data_dir. The device_token lets the
    # phone mint fresh sessions after app/PC restarts without a new code;
    # the PIN is kept only as a fallback for desktops that predate
    # persistent pairing. "DESCONECTAR" in the PC popup wipes the file.


    # ── crash diagnostics (temporary but harmless) ────────────────────────
    # Any exception escaping a Kivy callback closes the app silently; these
    # wrappers turn failures into on-screen text + a breadcrumb log in
    # user_data_dir/crash_log.txt, and faulthandler captures native faults.

    def _crash_log_path(self):
        return os.path.join(self.user_data_dir, "crash_log.txt")

    def _log_step(self, msg):
        try:
            with open(self._crash_log_path(), "a", encoding="utf-8") as fh:
                fh.write(f"{time.strftime('%H:%M:%S')} {msg}\n")
        except Exception:
            pass

    def _report_crash(self, where, exc):
        try:
            self._log_step(f"EXC {where}: {exc!r}\n{traceback.format_exc()}")
        except Exception:
            pass
        try:
            self._append_exchange(f"Erro em {where}", f"{type(exc).__name__}: {exc}")
        except Exception:
            pass
        try:
            self._status("ERRO REGISTRADO • VEJA O FEED")
        except Exception:
            pass

    def _safe_cb(self, fn):
        def _wrapped(_dt):
            try:
                fn(_dt)
            except Exception as exc:
                self._report_crash("callback", exc)
        return _wrapped

    def _send(self):
        self._log_step("_send begin")
        try:
            self._send_inner()
        except Exception as exc:
            self._report_crash("_send", exc)

    def _on_voice(self, value):
        try:
            self._on_voice_inner(value)
        except Exception as exc:
            self._report_crash("_on_voice", exc)

    def _desktop_state_path(self):
        return os.path.join(self.user_data_dir, "desktop_link.json")

    def _save_desktop_state(self, link):
        self._has_saved_desktop = True
        try:
            with open(self._desktop_state_path(), "w", encoding="utf-8") as fh:
                json.dump({
                    "base_url": link.base_url,
                    "pin": link.pairing_key,
                    "token": link.token,
                    "device_token": link.device_token,
                    "tls_fingerprint": link.tls_fingerprint,
                }, fh)
        except Exception as exc:
            print(f"[Jarvis Mobile] save desktop pairing: {exc}")

    def _load_desktop_state(self):
        try:
            with open(self._desktop_state_path(), encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) and data.get("base_url") else None
        except (OSError, ValueError):
            return None

    def _clear_desktop_state(self):
        self._has_saved_desktop = False
        try:
            os.remove(self._desktop_state_path())
        except OSError:
            pass

    def _restore_desktop_link(self, state=None):
        # Serialize restores: a send-triggered restore must never race a
        # second one (double device-login + interleaved state writes).
        lock = getattr(self, "_desktop_restore_lock", None)
        if lock is None:
            lock = self._desktop_restore_lock = threading.Lock()
        with lock:
            return self._restore_desktop_link_locked(state)

    def _restore_desktop_link_locked(self, state=None):
        """Rebuild a live DesktopLink from saved state, or None (call from a worker thread)."""
        state = state if state is not None else self._load_desktop_state()
        if not state or not state.get("base_url"):
            return None
        try:
            link = DesktopLink(
                state["base_url"],
                tls_fingerprint=state.get("tls_fingerprint", ""),
            )
            if state.get("device_token"):
                link.reconnect(state["device_token"])
            elif state.get("token") and state.get("pin"):
                link.token = state["token"]
                link.pairing_key = state["pin"]
                try:
                    link.get_command_status("0" * 32)  # 404 below = token still valid
                except DesktopLinkError as exc:
                    if "404" not in str(exc):
                        return None
            else:
                return None
        except Exception:
            return None
        self._save_desktop_state(link)
        return link

    def _open_desktop_settings(self):
        panel = BoxLayout(orientation="vertical", padding=dp(12), spacing=dp(8))
        panel.add_widget(Label(
            text="CONECTAR AO JARVIS DESKTOP",
            size_hint_y=None, height=dp(30), color=(0.45, 0.9, 1, 1),
        ))
        address = TextInput(
            text=self.desktop_url, multiline=False, size_hint_y=None,
            height=dp(43), hint_text="http://IP-DO-PC:8000 (ou https://...:8001)",
        )
        pin = TextInput(
            text="", multiline=False, password=False, size_hint_y=None,
            height=dp(43), hint_text="Codigo alfanumerico de 8 caracteres (ex.: AB2CD3EF)",
        )
        saved_state = self._load_desktop_state() or {}
        fingerprint = TextInput(
            text=saved_state.get("tls_fingerprint", ""), multiline=True,
            size_hint_y=None, height=dp(64),
            hint_text="TLS SHA-256 do Remote Control (obrigatorio em HTTPS)",
        )
        error_lbl = Label(
            text="", size_hint_y=None, height=dp(48), font_size="10sp",
            color=(1, 0.4, 0.4, 1),
        )
        panel.add_widget(Label(text="ENDERECO DO PC", size_hint_y=None, height=dp(18)))
        panel.add_widget(address)
        panel.add_widget(Label(text="CODIGO DE PAREAMENTO", size_hint_y=None, height=dp(18)))
        panel.add_widget(pin)
        panel.add_widget(Label(text="IMPRESSAO DIGITAL TLS", size_hint_y=None, height=dp(18)))
        panel.add_widget(fingerprint)
        panel.add_widget(error_lbl)
        panel.add_widget(Label(
            text="Em HTTPS, compare esta impressão com a exibida no painel do PC antes de parear.",
            size_hint_y=None, height=dp(32), font_size="10sp",
        ))
        buttons = BoxLayout(size_hint_y=None, height=dp(44), spacing=dp(8))
        cancel = Button(text="FECHAR")
        connect = Button(text="PAREAR", background_color=(0.02, 0.42, 0.68, 1))
        disconnect = Button(text="DESCONECTAR")
        buttons.add_widget(cancel)
        if self.desktop_link is not None:
            buttons.add_widget(disconnect)
        buttons.add_widget(connect)
        panel.add_widget(buttons)
        popup = Popup(
            title="JARVIS / LINK LOCAL", content=panel,
            size_hint=(0.94, 0.66), auto_dismiss=False,
        )
        cancel.bind(on_release=lambda *_: popup.dismiss())

        def disconnect_pc(*_):
            if self.desktop_link is not None:
                self.desktop_link.close()
            self.desktop_link = None
            self._clear_desktop_state()
            self._status("PC DESCONECTADO • MODO MÓVEL INDEPENDENTE")
            popup.dismiss()

        disconnect.bind(on_release=disconnect_pc)

        def pair_pc(*_):
            if self.desktop_busy:
                self._status("AGUARDE A CONEXÃO ATUAL")
                return
            self.desktop_busy = True
            self.desktop_url = address.text.strip()
            pairing_code = pin.text
            error_lbl.text = ""
            connect.disabled = True
            self._status("PAREANDO COM O PC…")

            def worker():
                link = None
                error = None
                try:
                    saved = self._load_desktop_state()
                    tls_pin = fingerprint.text.strip() or (saved or {}).get("tls_fingerprint", "")
                    link = DesktopLink(self.desktop_url, tls_fingerprint=tls_pin)
                    if not pairing_code.strip() and saved and saved.get("device_token"):
                        # Fixed sync: no code typed — reconnect the device
                        # this phone paired before.
                        link.reconnect(saved["device_token"])
                    else:
                        link.pair(pairing_code)
                except DesktopLinkError as exc:
                    error = str(exc)
                except Exception as exc:
                    # Never hide the real reason behind a generic sentence:
                    # SSL/urllib errors on Android used to show up as an
                    # unexplained "unexpected failure" with no action to take.
                    detail = str(exc).strip()
                    error = ("Falha inesperada ao conectar ao PC."
                             + (f" ({type(exc).__name__}: {detail[:120]})"
                                if detail else f" ({type(exc).__name__})"))
                def finish(_dt):
                    self.desktop_busy = False
                    connect.disabled = False
                    if error:
                        if link is not None:
                            link.close()
                        # Show the real reason inside the modal popup (the HUD
                        # status is behind it) and keep what the user typed so
                        # they can fix a single character instead of retyping.
                        error_lbl.text = error
                        self._status(error.upper())
                        return
                    previous = self.desktop_link
                    self.desktop_link = link
                    if previous is not None:
                        previous.close()
                    self._save_desktop_state(link)
                    pin.text = ""
                    error_lbl.text = ""
                    self._status("PC CONECTADO • SINCRONIZAÇÃO FIXA")
                    popup.dismiss()
                Clock.schedule_once(self._safe_cb(finish), 0)

            threading.Thread(target=worker, daemon=True, name="jarvis-desktop-pair").start()

        connect.bind(on_release=pair_pc)
        popup.open()

    def _send_to_desktop(self, command):
        # Never let a send-path failure escape into Kivy's main loop: an
        # unhandled exception there closes the whole app.
        try:
            self._send_to_desktop_inner(command)
        except Exception as exc:
            print(f"[Jarvis Mobile] send to desktop failed: {exc!r}")
            self.desktop_busy = False
            self._status("ERRO AO ENVIAR AO PC")

    def _send_to_desktop_inner(self, command):
        if self.desktop_busy:
            self._status("AGUARDE A CONEXÃO COM O PC")
            return
        link = self.desktop_link
        if link is None and not getattr(self, "_has_saved_desktop", False):
            message = "PC não conectado. Use o botão PC para parear; o modo móvel continua disponível."
            self._append_exchange(command, message)
            self._status("PC DESCONECTADO • COMANDO NÃO ENVIADO")
            return
        self.desktop_busy = True
        self._log_step('send_to_desktop: service start')
        service_started = self.desktop_task_service.start()
        self._log_step(f'send_to_desktop: service={service_started}')
        self._append_exchange(command, "Enviando ao PC... aguardando resposta.")
        self._status(
            "TAREFA PROTEGIDA EM SEGUNDO PLANO"
            if service_started else "ENVIANDO COMANDO CIFRADO AO PC..."
        )

        def worker():
            self._log_step('desktop worker begin')
            error = None
            command_status = None
            # NOTE: never assign to `link` in here — that makes it a worker
            # local and the read below raises UnboundLocalError before any
            # restore/send happens (shipped bug: every send died silently
            # right after "desktop worker begin" in the breadcrumb log).
            active_link = link
            try:
                if active_link is None:
                    # Saved pairing but no live link yet (app just opened
                    # while the PC was off): reconnect now, then send.
                    active_link = self._restore_desktop_link()
                self._log_step('worker: after restore')
                if active_link is None:
                    raise DesktopLinkError(
                        "PC não conectado. Use o botão PC para parear; "
                        "o modo móvel continua disponível.")
                self.desktop_link = active_link
                self._save_desktop_state(active_link)
                self._log_step('worker: before send_command')
                command_id = active_link.send_command(command)
                self._log_step(f'worker: sent {command_id}')

                progress_labels = {
                    "queued": "COMANDO NA FILA DO PC...",
                    "dispatching": "JARVIS NO PC ESTÁ PREPARANDO...",
                    "submitted": "JARVIS NO PC ESTÁ EXECUTANDO...",
                }

                def report_progress(status_update):
                    label = progress_labels.get(status_update.get("status"))
                    if label:
                        # The poller runs on a worker; Kivy widgets must only
                        # be touched from the UI thread.
                        Clock.schedule_once(
                            lambda _dt, _label=label: self._status(_label), 0
                        )

                command_status = active_link.wait_for_command(
                    command_id, timeout=150.0, on_status=report_progress
                )
                if command_status.get("status") == "completed":
                    # Native notification works independently of Kivy's UI clock.
                    self.command_notifier.notify_completion()
            except DesktopLinkError as exc:
                error = str(exc)
            except Exception:
                error = "Falha inesperada ao enviar ou acompanhar o comando no PC."
            finally:
                # Stop the native foreground service even if the Kivy activity is paused.
                if service_started:
                    self.desktop_task_service.stop()
            def finish(_dt):
                self.desktop_busy = False
                if error:
                    self._append_exchange(command, error)
                    self._status("PC INDISPONÍVEL OU SESSÃO EXPIRADA")
                    if "sessão expirada" in error.casefold():
                        if active_link is not None:
                            active_link.close()
                        if self.desktop_link is active_link:
                            self.desktop_link = None
                elif command_status and command_status.get("status") == "completed":
                    answer = str(command_status.get("response") or "").strip()
                    if answer:
                        self._append_exchange(command, answer)
                        self._status("RESPOSTA FINAL RECEBIDA DO PC")
                        self.reactor_core.set_mode("SPEAKING")
                        self.voice.speak(answer)
                        Clock.schedule_once(lambda _dt: self.reactor_core.set_mode("STANDBY"), 2.5)
                    else:
                        self._append_exchange(command, "O PC concluiu o turno, mas não enviou uma transcrição de texto.")
                        self._status("TURNO CONCLUÍDO • SEM TEXTO")
                elif command_status and command_status.get("status") == "timeout":
                    self._append_exchange(
                        command,
                        command_status.get("message") or "O PC ainda não confirmou a resposta final."
                    )
                    self._status("TEMPO ESGOTADO • PC SEM RESPOSTA FINAL")
                elif command_status and command_status.get("status") == "submitted":
                    self._append_exchange(command, "Comando encaminhado à IA do PC; aguardando resposta final.")
                    self._status("COMANDO ENCAMINHADO À IA DO PC")
                elif command_status and command_status.get("status") == "connection_lost":
                    message = command_status.get("message") or (
                        "A conexão caiu durante a consulta. O comando não foi reenviado "
                        "e pode continuar em execução no PC."
                    )
                    self._append_exchange(command, message)
                    self._status("LINK INTERROMPIDO • COMANDO NÃO REENVIADO")
                elif command_status and command_status.get("status") == "failed":
                    message = command_status.get("message") or "O PC não conseguiu encaminhar o comando."
                    self._append_exchange(command, message)
                    self._status("FALHA AO PROCESSAR NO PC")
                else:
                    self._append_exchange(
                        command,
                        "O comando foi recebido pelo PC e continua aguardando processamento. Você pode continuar usando o Jarvis móvel."
                    )
                    self._status("COMANDO NA FILA DO PC")
            Clock.schedule_once(self._safe_cb(finish), 0)

        threading.Thread(target=worker, daemon=True, name="jarvis-desktop-command").start()

    def _finish_online(self, generation, command, answer=None, error=None):
        if generation != self.online_generation:
            return
        self.online_busy = False
        if error:
            self.reactor_core.set_mode("ALERT")
            self._status("IA ONLINE INDISPONÍVEL")
            response = error
        else:
            self.reactor_core.set_mode("SPEAKING")
            response = answer
            self.online_history.extend([
                {"role": "user", "content": command},
                {"role": "assistant", "content": response},
            ])
            self.online_history = self.online_history[-8:]
            self._status("IA ONLINE PRONTA")
        self._append_exchange(command, response)
        self.voice.speak(response)
        Clock.schedule_once(lambda _dt: self.reactor_core.set_mode("STANDBY"), 2.5)

    def _ask_online(self, command):
        if self.online_busy:
            self._status("JÁ EXISTE UMA CONSULTA À IA EM ANDAMENTO")
            return
        assistant = self.online_assistant
        if assistant is None:
            self._status("CONFIGURE A IA ONLINE PRIMEIRO")
            return
        self.online_busy = True
        self.reactor_core.set_mode("THINKING")
        self.online_generation += 1
        generation = self.online_generation
        history = list(self.online_history)
        self._append_exchange(command, "Consultando IA online...")
        self._status("CONSULTANDO IA ONLINE...")

        def worker():
            try:
                answer = assistant.ask(command, history)
                Clock.schedule_once(
                    lambda _dt: self._finish_online(generation, command, answer=answer), 0
                )
            except OnlineAssistantError as exc:
                message = str(exc)
                Clock.schedule_once(
                    lambda _dt, value=message: self._finish_online(
                        generation, command, error=value
                    ), 0
                )
            except Exception as exc:
                print(f"[Jarvis Mobile] online assistant failure: {exc}")
                Clock.schedule_once(
                    lambda _dt: self._finish_online(
                        generation, command,
                        error="Ocorreu uma falha inesperada na conexão com a IA."
                    ), 0
                )

        threading.Thread(target=worker, daemon=True, name="jarvis-online-ai").start()

    def _send_inner(self):
        command = self.entry.text.strip()
        self._log_step(f"_send_inner cmd={command[:60]!r}")
        if not command:
            return
        self.entry.text = ""
        lowered = command.casefold()
        prefix = re.match(r"no (?:pc|computador)\b[\s,:]*", lowered)
        if prefix:
            desktop_command = command[prefix.end():].strip()
            if desktop_command:
                self._send_to_desktop(desktop_command)
            return
        result = self.engine.handle(command)
        self.reminder_scheduler.sync(self.engine.all_reminders())
        if getattr(result, "unavailable", False) or result.message.startswith("Esse comando ainda não está disponível"):
            # O nucleo local nao sabe executar isto (ex.: "abra o bloco de
            # notas"). Com o PC pareado, quem executa e o JARVIS do Windows -
            # nao a IA online do celular, que responde que nao tem acesso ao
            # computador. Sem PC pareado, mantem o fallback online anterior.
            if self.desktop_link is not None or getattr(self, "_has_saved_desktop", False):
                self._send_to_desktop(command)
            elif self.online_assistant:
                self._ask_online(command)
            else:
                self._append_exchange(command, result.message)
                self.voice.speak(result.message)
            return
        self._append_exchange(command, result.message)
        self.voice.speak(result.message)

    def _scroll_history(self):
        # The feed remains scrollable as the conversation grows.
        if self.feed.parent is not None:
            self.feed.parent.scroll_y = 0

    def on_stop(self):
        self.voice.close()
        if self.desktop_link is not None:
            self.desktop_link.close()
        self.desktop_link = None
        # Invalidate callbacks from requests that may still be finishing in the background.
        self.online_generation += 1
        # Drop the in-memory API credential and conversation when the app exits.
        if self.online_assistant is not None:
            self.online_assistant.close()
        self.online_assistant = None
        self.online_history.clear()
        self.online_busy = False


if __name__ == "__main__":
    from jarvis_mobile import extras, tool_layer  # noqa: F401  (a ordem importa)
    JarvisMobileApp().run()
