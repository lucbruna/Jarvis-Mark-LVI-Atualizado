from __future__ import annotations

from typing import Callable


class AndroidVoice:
    """Android-native speech adapter; gracefully degrades outside Android."""

    def __init__(self, on_text: Callable[[str], None], on_status: Callable[[str], None]):
        self.on_text = on_text
        self.on_status = on_status
        self._recognizer = None
        self._listener = None
        self._tts = None
        self._tts_listener = None

    def listen(self):
        try:
            from android.permissions import Permission, check_permission, request_permissions
            from jnius import PythonJavaClass, java_method, autoclass
            from kivy.clock import Clock

            if not check_permission(Permission.RECORD_AUDIO):
                request_permissions([Permission.RECORD_AUDIO])
                self.on_status("PERMISSÃO DE MICROFONE: AUTORIZE E TOQUE NOVAMENTE")
                return

            SpeechRecognizer = autoclass("android.speech.SpeechRecognizer")
            RecognizerIntent = autoclass("android.speech.RecognizerIntent")
            Intent = autoclass("android.content.Intent")
            PythonActivity = autoclass("org.kivy.android.PythonActivity")
            activity = PythonActivity.mActivity

            owner = self

            class Listener(PythonJavaClass):
                __javainterfaces__ = ["android/speech/RecognitionListener"]
                __javacontext__ = "app"

                @java_method("(Landroid/os/Bundle;)V")
                def onReadyForSpeech(self, _params):
                    Clock.schedule_once(lambda _dt: owner.on_status("OUVINDO…"), 0)

                @java_method("()V")
                def onBeginningOfSpeech(self):
                    pass

                @java_method("(F)V")
                def onRmsChanged(self, _rms):
                    pass

                @java_method("([B)V")
                def onBufferReceived(self, _buffer):
                    pass

                @java_method("()V")
                def onEndOfSpeech(self):
                    Clock.schedule_once(lambda _dt: owner.on_status("PROCESSANDO VOZ…"), 0)

                @java_method("(I)V")
                def onError(self, error):
                    Clock.schedule_once(lambda _dt: owner.on_status(f"VOZ NÃO RECONHECIDA ({error})"), 0)

                @java_method("(Landroid/os/Bundle;)V")
                def onResults(self, results):
                    choices = results.getStringArrayList(RecognizerIntent.EXTRA_RESULTS)
                    if choices and choices.size() > 0:
                        spoken = str(choices.get(0))
                        Clock.schedule_once(lambda _dt: owner.on_text(spoken), 0)
                    Clock.schedule_once(lambda _dt: owner.on_status("NÚCLEO LOCAL PRONTO"), 0)

                @java_method("(Landroid/os/Bundle;)V")
                def onPartialResults(self, _results):
                    pass

                @java_method("(ILandroid/os/Bundle;)V")
                def onEvent(self, _event, _params):
                    pass

            if self._recognizer is None:
                self._recognizer = SpeechRecognizer.createSpeechRecognizer(activity)
                self._listener = Listener()
                self._recognizer.setRecognitionListener(self._listener)

            intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH)
            intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE, "pt-BR")
            intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE_PREFERENCE, "pt-BR")
            intent.putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 1)
            self._recognizer.startListening(intent)
            self.on_status("INICIANDO MICROFONE…")
        except Exception as exc:
            self.on_status("RECONHECIMENTO DE VOZ INDISPONÍVEL")
            print(f"[Jarvis Mobile] speech recognition error: {exc}")

    def speak(self, text: str):
        try:
            from jnius import PythonJavaClass, java_method, autoclass
            from kivy.clock import Clock

            TextToSpeech = autoclass("android.speech.tts.TextToSpeech")
            Locale = autoclass("java.util.Locale")
            PythonActivity = autoclass("org.kivy.android.PythonActivity")
            owner = self

            class InitListener(PythonJavaClass):
                __javainterfaces__ = ["android/speech/tts/TextToSpeech$OnInitListener"]
                __javacontext__ = "app"

                @java_method("(I)V")
                def onInit(self, status):
                    if status == TextToSpeech.SUCCESS:
                        owner._tts.setLanguage(Locale.forLanguageTag("pt-BR"))
                        Clock.schedule_once(lambda _dt: owner._tts.speak(text, TextToSpeech.QUEUE_FLUSH, None, "jarvis-mobile"), 0)

            if self._tts is None:
                self._tts_listener = InitListener()
                self._tts = TextToSpeech(PythonActivity.mActivity, self._tts_listener)
            else:
                self._tts.speak(text, TextToSpeech.QUEUE_FLUSH, None, "jarvis-mobile")
        except Exception as exc:
            print(f"[Jarvis Mobile] text-to-speech unavailable: {exc}")

    def close(self):
        try:
            if self._recognizer is not None:
                self._recognizer.destroy()
            if self._tts is not None:
                self._tts.stop()
                self._tts.shutdown()
        except Exception:
            pass
