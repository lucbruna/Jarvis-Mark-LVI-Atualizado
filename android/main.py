from __future__ import annotations

import math
from pathlib import Path

from kivy.app import App
from kivy.clock import Clock
from kivy.graphics import Color, Ellipse, Line
from kivy.metrics import dp
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.button import Button
from kivy.uix.label import Label
from kivy.uix.scrollview import ScrollView
from kivy.uix.textinput import TextInput
from kivy.uix.widget import Widget

from jarvis_mobile.engine import MobileEngine
from jarvis_mobile.voice import AndroidVoice
from jarvis_mobile.notifications import AndroidReminderScheduler


class ReactorCore(Widget):
    """Lightweight animated HUD core drawn with Kivy primitives (no GPU assets)."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.phase = 0.0
        self.bind(pos=self.redraw, size=self.redraw)
        Clock.schedule_interval(self._tick, 1 / 30)

    def _tick(self, dt):
        self.phase = (self.phase + dt * 42.0) % 360.0
        self.redraw()

    def redraw(self, *_):
        self.canvas.clear()
        cx, cy = self.center
        radius = min(self.width, self.height) * 0.37
        pulse = 1.0 + 0.035 * math.sin(math.radians(self.phase * 2.0))
        with self.canvas:
            Color(0.04, 0.62, 0.92, 0.08)
            Ellipse(pos=(cx - radius * 1.35, cy - radius * 1.35),
                    size=(radius * 2.7, radius * 2.7))
            Color(0.08, 0.72, 1.0, 0.72)
            Line(circle=(cx, cy, radius * 1.18, self.phase, self.phase + 235), width=1.15)
            Color(0.18, 0.9, 1.0, 0.5)
            Line(circle=(cx, cy, radius * 0.96, -self.phase * 0.7,
                         270 - self.phase * 0.7), width=1.0)
            Color(0.08, 0.55, 0.9, 0.75)
            Line(circle=(cx, cy, radius * 0.72), width=1.0)
            for index in range(12):
                angle = math.radians(self.phase + index * 30)
                inner = radius * 0.82
                outer = radius * (0.91 if index % 3 == 0 else 0.87)
                Line(points=[
                    cx + math.cos(angle) * inner, cy + math.sin(angle) * inner,
                    cx + math.cos(angle) * outer, cy + math.sin(angle) * outer,
                ], width=1.1)
            Color(0.12, 0.72, 1.0, 0.22)
            Ellipse(pos=(cx - radius * 0.53 * pulse, cy - radius * 0.53 * pulse),
                    size=(radius * 1.06 * pulse, radius * 1.06 * pulse))
            Color(0.22, 0.88, 1.0, 0.95)
            Ellipse(pos=(cx - radius * 0.34, cy - radius * 0.34),
                    size=(radius * 0.68, radius * 0.68))
            Color(0.02, 0.12, 0.22, 1)
            Ellipse(pos=(cx - radius * 0.27, cy - radius * 0.27),
                    size=(radius * 0.54, radius * 0.54))
            Color(0.42, 0.94, 1.0, 0.95)
            Line(circle=(cx, cy, radius * 0.2), width=1.1)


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

        root = BoxLayout(orientation="vertical", padding=dp(16), spacing=dp(9))
        with root.canvas.before:
            Color(0.012, 0.022, 0.052, 1)
            self._bg = Ellipse(pos=root.pos, size=root.size)
        root.bind(pos=self._sync_bg, size=self._sync_bg)

        header = BoxLayout(size_hint_y=None, height=dp(54), orientation="vertical", spacing=0)
        header.add_widget(Label(
            text="[b]J A R V I S[/b]", markup=True, font_size="25sp",
            color=(0.78, 0.94, 1, 1), halign="center",
        ))
        header.add_widget(Label(
            text="[color=36cfff]M O B I L E   / /   A U T O N O M O[/color]",
            markup=True, font_size="9sp", halign="center",
        ))
        root.add_widget(header)

        self.status = Label(
            text="● NÚCLEO LOCAL PRONTO", color=(0.2, 0.9, 1, 1),
            size_hint_y=None, height=dp(25), font_size="11sp",
        )
        root.add_widget(self.status)

        core = ReactorCore(size_hint_y=None, height=dp(178))
        root.add_widget(core)

        self.feed = Label(
            text="[b][color=42d9ff]JARVIS[/color][/b]\nSistema móvel iniciado. Posso executar tarefas locais sem conexão com o PC.",
            markup=True, halign="left", valign="top", size_hint_y=None,
            color=(0.82, 0.91, 1, 1), font_size="14sp",
        )
        self.feed.bind(
            width=lambda instance, value: setattr(instance, "text_size", (value, None)),
            texture_size=lambda instance, value: setattr(instance, "height", value[1] + dp(20)),
        )
        history = ScrollView(
            size_hint=(1, 1), do_scroll_x=False, bar_width=dp(3),
            scroll_type=["bars", "content"],
        )
        history.add_widget(self.feed)
        root.add_widget(history)

        self.entry = TextInput(
            hint_text="Fale ou digite um comando…", multiline=False,
            size_hint_y=None, height=dp(49), font_size="15sp",
            background_normal="", background_active="",
            background_color=(0.035, 0.075, 0.13, 1),
            foreground_color=(0.9, 0.97, 1, 1),
            hint_text_color=(0.38, 0.58, 0.7, 1),
            cursor_color=(0.2, 0.85, 1, 1), padding=(dp(12), dp(13)),
        )
        self.entry.bind(on_text_validate=lambda *_: self._send())
        root.add_widget(self.entry)

        actions = BoxLayout(size_hint_y=None, height=dp(48), spacing=dp(9))
        send = Button(
            text="EXECUTAR", background_normal="", background_down="",
            background_color=(0.02, 0.42, 0.68, 1), color=(0.92, 0.98, 1, 1),
            font_size="13sp",
        )
        send.bind(on_release=lambda *_: self._send())
        mic = Button(
            text="◉  VOZ", background_normal="", background_down="",
            background_color=(0.055, 0.16, 0.27, 1), color=(0.35, 0.88, 1, 1),
            font_size="13sp",
        )
        mic.bind(on_release=lambda *_: self.voice.listen())
        actions.add_widget(send)
        actions.add_widget(mic)
        root.add_widget(actions)

        root.add_widget(Label(
            text="[color=32718d]MODO INDEPENDENTE  •  PC OPCIONAL[/color]",
            markup=True, size_hint_y=None, height=dp(18), font_size="9sp",
        ))
        return root

    def _sync_bg(self, widget, _value):
        # Use a rectangle so the background covers the complete responsive layout.
        self._bg.pos = widget.pos
        self._bg.size = widget.size

    def _status(self, value):
        self.status.text = "● " + value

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
        self.feed.text += (
            f"\n\n[b][color=67dfff]VOCÊ[/color][/b]\n{command}"
            f"\n\n[b][color=42d9ff]JARVIS[/color][/b]\n{result.message}"
        )
        Clock.schedule_once(lambda _dt: self._scroll_history(), 0.05)
        self.voice.speak(result.message)

    def _scroll_history(self):
        # The feed remains scrollable as the conversation grows.
        if self.feed.parent is not None:
            self.feed.parent.scroll_y = 0

    def on_stop(self):
        self.voice.close()


if __name__ == "__main__":
    JarvisMobileApp().run()
