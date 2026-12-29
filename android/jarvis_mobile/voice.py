from __future__ import annotations

from typing import Callable, Optional


class AndroidVoice:
    """Android-native speech adapter with lifecycle and async-TTS safeguards."""

    def __init__(self, on_text: Callable[[str], None], on_status: Callable[[str], None],
                 on_partial: Optional[Callable[[str], None]] = None):
        self.on_text = on_text
        self.on_status = on_status
        self.on_partial = on_partial
        self._recognizer = None
        self._listener = None
        self._cleanup_runnable = None
        self._listening = False
        self._start_pending = False
        self._start_runnable = None
        self._speech_started = False
        self._speech_peak_rms = None
        self._tts = None
        self._tts_listener = None
        self._tts_ready = False
        self._pending_speech: Optional[str] = None
        self._closed = False
        self._paused = False

    def listen(self):
        """Dispatch every SpeechRecognizer operation onto Android's main thread.

        Kivy's Python/UI thread is not guaranteed to be Android's main Looper.
        SpeechRecognizer throws RuntimeException when created or used elsewhere.
        """
        if self._closed:
            self.on_status("VOZ INDISPONÍVEL: APLICAÇÃO ENCERRADA")
            return
        if self._paused:
            self.on_status("VOZ DISPONÍVEL QUANDO O JARVIS ESTIVER EM PRIMEIRO PLANO")
            return
        if self._listening or self._start_pending:
            self.on_status("JÁ ESTOU OUVINDO…")
            return

        self._start_pending = True
        owner = self
        try:
            from jnius import PythonJavaClass, java_method, autoclass

            activity = autoclass("org.kivy.android.PythonActivity").mActivity

            class StartRunnable(PythonJavaClass):
                __javainterfaces__ = ["java/lang/Runnable"]
                __javacontext__ = "app"

                @java_method("()V")
                def run(self):
                    owner._start_pending = False
                    owner._start_runnable = None
                    owner._listen_on_android_ui_thread()

            # Keep the proxy alive until Android executes run().
            self._start_runnable = StartRunnable()
            activity.runOnUiThread(self._start_runnable)
        except Exception as exc:
            self._start_pending = False
            detail = " ".join(str(exc).split())[:100]
            self.on_status(
                f"FALHA AO ACIONAR THREAD ANDROID: {exc.__class__.__name__} {detail}".strip()
            )

    def _listen_on_android_ui_thread(self):
        if self._closed:
            self.on_status("VOZ INDISPONÍVEL: APLICAÇÃO ENCERRADA")
            return
        if self._paused:
            self.on_status("VOZ DISPONÍVEL QUANDO O JARVIS ESTIVER EM PRIMEIRO PLANO")
            return
        if self._listening:
            self.on_status("JÁ ESTOU OUVINDO…")
            return

        stage = "PREPARANDO API DE VOZ"
        try:
            from android.permissions import Permission, check_permission, request_permissions
            from jnius import PythonJavaClass, java_method, autoclass
            from kivy.clock import Clock

            if not check_permission(Permission.RECORD_AUDIO):
                request_permissions([Permission.RECORD_AUDIO])
                self.on_status("PERMISSÃO DE MICROFONE: AUTORIZE E TOQUE NOVAMENTE")
                return

            stage = "CARREGANDO SERVIÇO NATIVO"
            SpeechRecognizer = autoclass("android.speech.SpeechRecognizer")
            RecognizerIntent = autoclass("android.speech.RecognizerIntent")
            Intent = autoclass("android.content.Intent")
            PythonActivity = autoclass("org.kivy.android.PythonActivity")
            activity = PythonActivity.mActivity

            if not SpeechRecognizer.isRecognitionAvailable(activity):
                self.on_status("RECONHECIMENTO DE VOZ NÃO DISPONÍVEL NESTE APARELHO")
                return

            owner = self

            class Listener(PythonJavaClass):
                __javainterfaces__ = ["android/speech/RecognitionListener"]
                __javacontext__ = "app"

                @java_method("(Landroid/os/Bundle;)V")
                def onReadyForSpeech(self, _params):
                    owner._speech_started = False
                    owner._speech_peak_rms = None
                    Clock.schedule_once(lambda _dt: owner.on_status("OUVINDO…"), 0)

                @java_method("()V")
                def onBeginningOfSpeech(self):
                    owner._speech_started = True
                    Clock.schedule_once(lambda _dt: owner.on_status("CAPTANDO SUA VOZ…"), 0)

                @java_method("(F)V")
                def onRmsChanged(self, rms):
                    try:
                        level = float(rms)
                        previous = owner._speech_peak_rms
                        owner._speech_peak_rms = level if previous is None else max(previous, level)
                    except Exception:
                        pass

                @java_method("([B)V")
                def onBufferReceived(self, _buffer):
                    pass

                @java_method("()V")
                def onEndOfSpeech(self):
                    Clock.schedule_once(lambda _dt: owner.on_status("PROCESSANDO VOZ…"), 0)

                @java_method("(I)V")
                def onError(self, error):
                    if not owner._listening:
                        return
                    owner._listening = False
                    try:
                        print(
                            "[Jarvis Mobile] speech onError="
                            + str(int(error))
                            + " began="
                            + str(owner._speech_started)
                            + " peak_rms="
                            + str(owner._speech_peak_rms)
                        )
                    except Exception:
                        pass
                    if int(error) == 7:
                        if owner._speech_started:
                            message = "OUVI SUA VOZ, MAS O RECONHECEDOR NÃO CONSEGUIU IDENTIFICAR AS PALAVRAS. TENTE FALAR MAIS PERTO DO MICROFONE."
                        else:
                            message = "NENHUMA FALA FOI DETECTADA PELO RECONHECEDOR. VERIFIQUE O MICROFONE E TENTE NOVAMENTE."
                    else:
                        message = owner._speech_error(error)
                    Clock.schedule_once(lambda _dt: owner.on_status(message), 0)

                @java_method("(Landroid/os/Bundle;)V")
                def onResults(self, results):
                    if not owner._listening:
                        return
                    owner._listening = False
                    choices = results.getStringArrayList(RecognizerIntent.EXTRA_RESULTS)
                    if choices and choices.size() > 0:
                        spoken = str(choices.get(0)).strip()
                        if spoken:
                            Clock.schedule_once(lambda _dt: owner.on_text(spoken), 0)
                            Clock.schedule_once(lambda _dt: owner.on_status("COMANDO RECEBIDO"), 0)
                    else:
                        print(
                            "[Jarvis Mobile] speech onResults empty; began="
                            + str(owner._speech_started)
                            + " peak_rms="
                            + str(owner._speech_peak_rms)
                        )
                        message = (
                            "OUVI SUA VOZ, MAS NÃO CONSEGUI TRANSCREVER. TENTE FALAR MAIS DEVAGAR."
                            if owner._speech_started
                            else "NENHUMA FALA FOI DETECTADA. VERIFIQUE O MICROFONE."
                        )
                        Clock.schedule_once(lambda _dt: owner.on_status(message), 0)

                @java_method("(Landroid/os/Bundle;)V")
                def onPartialResults(self, _results):
                    # Disabled: streaming partials into the UI correlated
                    # with the app closing mid-speech in the e426e46 build
                    # (binder-thread callback + Clock churn). Final results
                    # only, as before; silence windows below do the work.
                    pass

                @java_method("(ILandroid/os/Bundle;)V")
                def onEvent(self, _event, _params):
                    pass

            stage = "CRIANDO RECONHECEDOR ANDROID"
            if self._recognizer is None:
                self._recognizer = SpeechRecognizer.createSpeechRecognizer(activity)
                self._listener = Listener()
                self._recognizer.setRecognitionListener(self._listener)

            intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH)
            intent.putExtra(
                RecognizerIntent.EXTRA_LANGUAGE_MODEL,
                RecognizerIntent.LANGUAGE_MODEL_FREE_FORM,
            )
            intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE, "pt-BR")
            intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE_PREFERENCE, "pt-BR")
            intent.putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 1)
            # Silence windows: defaults on many devices finalize after a
            # ~1.5-2s pause ("possibly complete"), truncating longer
            # requests mid-sentence and sending the fragment. Ask for
            # conversation-length pauses instead (honored by Google's
            # service; harmless where ignored).
            # Store timing extras as primitive longs through Bundle.putLong().
            # Intent.putExtra() is overloaded; java.lang.Long may select its
            # Serializable overload and store an object instead of a primitive,
            # which can trigger a RuntimeException in speech services.
            Bundle = autoclass("android.os.Bundle")
            speech_extras = Bundle()
            speech_extras.putLong(
                RecognizerIntent.EXTRA_SPEECH_INPUT_POSSIBLY_COMPLETE_SILENCE_LENGTH_MILLIS,
                7000,
            )
            speech_extras.putLong(
                RecognizerIntent.EXTRA_SPEECH_INPUT_COMPLETE_SILENCE_LENGTH_MILLIS,
                10000,
            )
            speech_extras.putLong(
                RecognizerIntent.EXTRA_SPEECH_INPUT_MINIMUM_LENGTH_MILLIS,
                1000,
            )
            intent.putExtras(speech_extras)
            stage = "CHAMANDO STARTLISTENING"
            self._speech_started = False
            self._speech_peak_rms = None
            self._listening = True
            self.on_status("INICIANDO MICROFONE…")
            self._recognizer.startListening(intent)
        except Exception as exc:
            self._listening = False
            self._start_pending = False
            self._start_runnable = None
            # Release a native recognizer after a failed start; Android may
            # otherwise retain a broken instance and reject every later tap.
            # This method already executes on Android's main thread.
            self._destroy_recognizer_sync()
            detail = " ".join(str(exc).split())[:75]
            exception_name = exc.__class__.__name__
            self.on_status(f"FALHA NO MICROFONE [{stage}]: {exception_name} {detail}".strip())
            try:
                import traceback
                print("[Jarvis Mobile] speech recognition traceback:\\n" + traceback.format_exc())
            except Exception:
                print(f"[Jarvis Mobile] speech recognition error: {exception_name}: {exc}")

    @staticmethod
    def _speech_error(error: int) -> str:
        # Codes follow SpeechRecognizer.ERROR_* constants.
        messages = {
            1: "TEMPO ESGOTADO AO CONECTAR AO SERVIÇO DE VOZ",
            2: "FALHA NA REDE DE RECONHECIMENTO",
            3: "FALHA NO ÁUDIO DO MICROFONE",
            4: "ERRO DO SERVIÇO DE RECONHECIMENTO DE VOZ",
            5: "ERRO DO CLIENTE DE RECONHECIMENTO DE VOZ",
            6: "NENHUMA FALA DETECTADA",
            7: "NÃO ENTENDI. TENTE NOVAMENTE.",
            8: "RECONHECEDOR OCUPADO. TENTE NOVAMENTE.",
            9: "PERMISSÃO DE MICROFONE NEGADA",
            10: "MUITAS SOLICITAÇÕES DE VOZ. AGUARDE E TENTE NOVAMENTE.",
            11: "SERVIÇO DE VOZ DESCONECTADO. TENTE NOVAMENTE.",
            12: "IDIOMA PT-BR NÃO SUPORTADO PELO RECONHECEDOR",
            13: "MODELO DE VOZ PT-BR INDISPONÍVEL. VERIFIQUE O DOWNLOAD DO IDIOMA",
            14: "NÃO FOI POSSÍVEL VERIFICAR O SUPORTE DO RECONHECEDOR",
            15: "RECONHECEDOR NÃO PERMITE ACOMPANHAR DOWNLOAD DO MODELO",
        }
        return messages.get(int(error), f"ERRO NO RECONHECIMENTO DE VOZ ({error})")

    def _destroy_recognizer_sync(self):
        """Cancel/destroy immediately when already on Android's main thread."""
        recognizer = self._recognizer
        self._recognizer = None
        self._listener = None
        self._cleanup_runnable = None
        if recognizer is None:
            return
        try:
            recognizer.cancel()
            recognizer.destroy()
        except Exception as exc:
            print(f"[Jarvis Mobile] speech cleanup: {exc}")

    def _release_recognizer(self):
        """Release native audio resources on Android's main thread.

        SpeechRecognizer.cancel()/destroy() must run on the main Looper; the
        Kivy thread is not guaranteed to be that thread. Off Android (tests),
        fall back to synchronous cleanup.
        """
        recognizer = self._recognizer
        self._recognizer = None
        self._listener = None
        self._start_pending = False
        self._start_runnable = None
        self._cleanup_runnable = None
        if recognizer is None:
            return

        try:
            from jnius import PythonJavaClass, java_method, autoclass

            activity = autoclass("org.kivy.android.PythonActivity").mActivity
            owner = self

            class CleanupRunnable(PythonJavaClass):
                __javainterfaces__ = ["java/lang/Runnable"]
                __javacontext__ = "app"

                @java_method("()V")
                def run(self):
                    owner._cleanup_runnable = None
                    try:
                        recognizer.cancel()
                        recognizer.destroy()
                    except Exception as exc:
                        print(f"[Jarvis Mobile] speech cleanup: {exc}")

            runnable = CleanupRunnable()
            self._cleanup_runnable = runnable
            activity.runOnUiThread(runnable)
        except Exception:
            self._cleanup_runnable = None
            try:
                recognizer.cancel()
                recognizer.destroy()
            except Exception as exc:
                print(f"[Jarvis Mobile] speech cleanup: {exc}")

    def speak(self, text: str):
        phrase = str(text or "").strip()
        if not phrase or self._closed:
            return
        if self._paused:
            self._pending_speech = phrase
            return

        try:
            from jnius import PythonJavaClass, java_method, autoclass
            from kivy.clock import Clock

            TextToSpeech = autoclass("android.speech.tts.TextToSpeech")
            Locale = autoclass("java.util.Locale")
            PythonActivity = autoclass("org.kivy.android.PythonActivity")
            owner = self

            if self._tts is not None and self._tts_ready:
                self._tts.speak(
                    phrase, TextToSpeech.QUEUE_FLUSH, None, "jarvis-mobile"
                )
                return

            # Keep only the latest response while Android initializes its TTS engine.
            self._pending_speech = phrase
            if self._tts is None:
                class InitListener(PythonJavaClass):
                    __javainterfaces__ = ["android/speech/tts/TextToSpeech$OnInitListener"]
                    __javacontext__ = "app"

                    @java_method("(I)V")
                    def onInit(self, status):
                        if status == TextToSpeech.SUCCESS and not owner._closed:
                            def finish_init(_dt):
                                try:
                                    language_result = owner._tts.setLanguage(
                                        Locale.forLanguageTag("pt-BR")
                                    )
                                    if language_result < 0:
                                        owner.on_status("VOZ SINTÉTICA PT-BR INDISPONÍVEL")
                                        return
                                    owner._tts_ready = True
                                    pending = owner._pending_speech
                                    if owner._paused:
                                        return
                                    owner._pending_speech = None
                                    if pending:
                                        owner._tts.speak(
                                            pending,
                                            TextToSpeech.QUEUE_FLUSH,
                                            None,
                                            "jarvis-mobile",
                                        )
                                except Exception as exc:
                                    owner.on_status("FALHA AO PREPARAR A VOZ")
                                    print(f"[Jarvis Mobile] TTS init error: {exc}")

                            Clock.schedule_once(finish_init, 0)
                        else:
                            owner._pending_speech = None
                            Clock.schedule_once(
                                lambda _dt: owner.on_status("SÍNTESE DE VOZ INDISPONÍVEL"),
                                0,
                            )

                self._tts_listener = InitListener()
                self._tts = TextToSpeech(
                    PythonActivity.mActivity, self._tts_listener
                )
        except Exception as exc:
            self.on_status("SÍNTESE DE VOZ INDISPONÍVEL")
            print(f"[Jarvis Mobile] text-to-speech unavailable: {exc}")

    def pause(self):
        """Stop foreground-only audio while keeping the adapter reusable."""
        if self._closed or self._paused:
            return
        self._paused = True
        self._listening = False
        self._release_recognizer()
        try:
            if self._tts is not None:
                self._tts.stop()
        except Exception as exc:
            print(f"[Jarvis Mobile] TTS pause cleanup: {exc}")

    def resume(self):
        """Re-enable voice after the app returns to the foreground."""
        if self._closed:
            return
        self._paused = False
        pending = self._pending_speech
        if pending and self._tts is not None and self._tts_ready:
            self._pending_speech = None
            try:
                from jnius import autoclass
                TextToSpeech = autoclass("android.speech.tts.TextToSpeech")
                self._tts.speak(
                    pending, TextToSpeech.QUEUE_FLUSH, None, "jarvis-mobile"
                )
            except Exception as exc:
                self._pending_speech = pending
                print(f"[Jarvis Mobile] TTS resume error: {exc}")

    def close(self):
        self._closed = True
        self._paused = True
        self._listening = False
        self._pending_speech = None
        self._release_recognizer()
        try:
            if self._tts is not None:
                self._tts.stop()
                self._tts.shutdown()
        except Exception as exc:
            print(f"[Jarvis Mobile] TTS cleanup: {exc}")
        finally:
            self._tts = None
            self._tts_listener = None
            self._tts_ready = False
