from __future__ import annotations

from pathlib import Path

from kivy.app import App
from kivy.clock import Clock
from kivy.metrics import dp
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.button import Button
from kivy.uix.label import Label
from kivy.uix.textinput import TextInput

from jarvis_mobile.engine import MobileEngine
from jarvis_mobile.voice import AndroidVoice
from jarvis_mobile.notifications import AndroidReminderScheduler


class JarvisMobileApp(App):
    title = "JARVIS MOBILE"

    def build(self):
        self.engine = MobileEngine(self.user_data_dir)
        self.reminder_scheduler = AndroidReminderScheduler()
        self.reminder_scheduler.sync(self.engine.all_reminders())
        self.voice = AndroidVoice(
            on_text=lambda value: Clock.schedule_once(lambda _dt: self._on_voice(value), 0),
            on_status=lambda value: Clock.schedule_once(lambda _dt: self._status(value), 0),
        )

        root = BoxLayout(orientation="vertical", padding=dp(18), spacing=dp(12))
        root.canvas.before.clear()
        with root.canvas.before:
            from kivy.graphics import Color, Rectangle
            Color(0.025, 0.035, 0.075, 1)
            self._bg = Rectangle(pos=root.pos, size=root.size)
        root.bind(pos=self._sync_bg, size=self._sync_bg)

        header = Label(
            text="[b]J A R V I S[/b]\n[color=42d9ff]MOBILE // INDEPENDENT CORE[/color]",
            markup=True, font_size="23sp", size_hint_y=None, height=dp(82),
        )
        root.add_widget(header)

        self.status = Label(
            text="NÚCLEO LOCAL PRONTO", color=(0.25, 0.85, 1, 1),
            size_hint_y=None, height=dp(28), font_size="12sp",
        )
        root.add_widget(self.status)

        self.feed = Label(
            text="[b]JARVIS[/b]\nSistema móvel iniciado. Posso executar comandos locais e manter suas tarefas neste aparelho.",
            markup=True, halign="left", valign="top", color=(0.85, 0.91, 1, 1),
        )
        self.feed.bind(size=lambda instance, value: setattr(instance, "text_size", value))
        root.add_widget(self.feed)

        self.entry = TextInput(
            hint_text="Digite um comando para o Jarvis…", multiline=False,
            size_hint_y=None, height=dp(52), font_size="16sp",
            background_color=(0.06, 0.09, 0.16, 1),
            foreground_color=(0.9, 0.96, 1, 1), cursor_color=(0.2, 0.8, 1, 1),
        )
        self.entry.bind(on_text_validate=lambda *_: self._send())
        root.add_widget(self.entry)

        actions = BoxLayout(size_hint_y=None, height=dp(52), spacing=dp(8))
        send = Button(text="ENVIAR", background_normal="", background_color=(0.02, 0.48, 0.72, 1))
        send.bind(on_release=lambda *_: self._send())
        mic = Button(text="🎙 FALAR", background_normal="", background_color=(0.12, 0.2, 0.34, 1))
        mic.bind(on_release=lambda *_: self.voice.listen())
        actions.add_widget(send)
        actions.add_widget(mic)
        root.add_widget(actions)

        footer = Label(
            text="MODO LOCAL • O PC NÃO É NECESSÁRIO PARA AS TAREFAS LOCAIS",
            size_hint_y=None, height=dp(30), font_size="9sp",
            color=(0.35, 0.65, 0.78, 1),
        )
        root.add_widget(footer)
        return root

    def _sync_bg(self, widget, _value):
        self._bg.pos = widget.pos
        self._bg.size = widget.size

    def _status(self, value):
        self.status.text = value

    def _on_voice(self, value):
        self.entry.text = value
        self._send()

    def _send(self):
        command = self.entry.text.strip()
        if not command:
            return
        self.entry.text = ""
        result = self.engine.handle(command)
        self.reminder_scheduler.sync(self.engine.all_reminders())
        self.feed.text = f"[b]VOCÊ[/b]\n{command}\n\n[b]JARVIS[/b]\n{result.message}"
        self.voice.speak(result.message)

    def on_stop(self):
        self.voice.close()


if __name__ == "__main__":
    JarvisMobileApp().run()
