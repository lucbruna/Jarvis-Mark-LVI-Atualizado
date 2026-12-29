"""Recursos do APK v8: Gemini nativo, voz natural, OCR/anexos, conversa e chave salva.

Reconstruído a partir do bytecode do APK. Importado por main.py antes de abrir o app;
cada bloco substitui um método do app original.
"""
import os
import sys

import certifi
os.environ['SSL_CERT_FILE'] = certifi.where()

from kivy.clock import Clock
from jarvis_mobile import online as _online

_app = vars(sys.modules['__main__'])
_App = _app['JarvisMobileApp']
_Voice = _app['AndroidVoice']
_GEMINI = 'https://generativelanguage.googleapis.com/v1beta/openai/chat/completions'


# ---------- Gemini como padrão ----------
_build = _App.build


def build(self):
    root = _build(self)
    self.online_provider = 'Gemini'
    self.online_endpoint = _GEMINI
    self.online_model = 'gemini-3.5-flash-lite'
    return root


_App.build = build

# ---------- certificados do Android ----------
import ssl


def _ssl_context():
    context = ssl.create_default_context()
    context.load_verify_locations(cadata=certifi.contents())
    for folder in ('/apex/com.android.conscrypt/cacerts', '/system/etc/security/cacerts'):
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for name in names:
            try:
                with open(os.path.join(folder, name), encoding='ascii', errors='ignore') as f:
                    pem = f.read()
                end = '-----END CERTIFICATE-----'
                pem = pem[pem.index('-----BEGIN CERTIFICATE-----'):pem.index(end) + len(end)]
                context.load_verify_locations(cadata=pem)
            except (OSError, ValueError, ssl.SSLError):
                continue
    return context


_context = [None]

_urlopen = _online.urlopen
_detail = ['']


def urlopen(*args, **kwargs):
    _detail[0] = ''
    try:
        if _context[0] is None:
            _context[0] = _ssl_context()
        kwargs.setdefault('context', _context[0])
        return _urlopen(*args, **kwargs)
    except Exception as exc:
        text = str(exc)
        if hasattr(exc, 'read'):
            try:
                text += ' ' + exc.read().decode('utf-8', 'replace')
            except Exception:
                pass
        _detail[0] = ' '.join(text.split())[:300]
        raise


_online.urlopen = urlopen

_finish = _App._finish_online


def _finish_online(self, generation, command, *args, **kwargs):
    if kwargs.get('error') and _detail[0]:
        safe = _detail[0].replace('[', '(').replace(']', ')')
        kwargs['error'] = kwargs['error'] + '\nDetalhe: ' + safe
    return _finish(self, generation, command, *args, **kwargs)


_App._finish_online = _finish_online

# ---------- reconhecimento de voz pela tela nativa do Android ----------
# The ACTION_RECOGNIZE_SPEECH activity is the voice path that worked on this
# device before bafa332. It lets the system voice service handle permissions,
# language model downloads and detailed error UI, while Jarvis receives the
# final transcript via on_activity_result. Embedded SpeechRecognizer in
# voice.py stays as a fallback when no voice-input activity can be resolved.
_REQUEST = 4711
_native_listen = _Voice.listen


def listen(self):
    if self._closed:
        return self.on_status('VOZ INDISPONÍVEL: APLICAÇÃO ENCERRADA')
    if self._paused:
        return self.on_status('VOZ DISPONÍVEL QUANDO O JARVIS ESTIVER EM PRIMEIRO PLANO')
    if self._listening or self._start_pending or getattr(self, '_native_voice_pending', False):
        return self.on_status('JÁ ESTOU OUVINDO…')
    self._native_voice_pending = True
    try:
        from jnius import PythonJavaClass, autoclass, java_method
        from android import activity as android_activity

        Intent = autoclass('android.content.Intent')
        Speech = autoclass('android.speech.RecognizerIntent')
        current = _activity()

        if not getattr(self, '_bound', False):
            def on_result(request, result, data):
                if request != _REQUEST or self._closed:
                    return
                self._native_voice_pending = False
                text = ''
                if result == -1 and data is not None:
                    found = data.getStringArrayListExtra(Speech.EXTRA_RESULTS)
                    if found and found.size():
                        text = str(found.get(0)).strip()
                if text:
                    Clock.schedule_once(lambda _dt: self.on_text(text), 0.3)
                elif result == -1:
                    Clock.schedule_once(
                        lambda _dt: self.on_status('NENHUMA FALA DETECTADA'), 0.3
                    )
                else:
                    Clock.schedule_once(
                        lambda _dt: self.on_status('CAPTURA DE VOZ CANCELADA'), 0.3
                    )

            android_activity.bind(on_activity_result=on_result)
            self._bound = True

        intent = Intent(Speech.ACTION_RECOGNIZE_SPEECH)
        intent.putExtra(Speech.EXTRA_LANGUAGE_MODEL, Speech.LANGUAGE_MODEL_FREE_FORM)
        intent.putExtra(Speech.EXTRA_LANGUAGE, 'pt-BR')
        intent.putExtra(Speech.EXTRA_MAX_RESULTS, 1)
        matches = current.getPackageManager().queryIntentActivities(intent, 0)
        if not matches or (matches.size() if hasattr(matches, 'size') else len(matches)) == 0:
            self._native_voice_pending = False
            self.on_status('TELA DE VOZ NATIVA AUSENTE • USANDO RECONHECEDOR EMBUTIDO')
            return _native_listen(self)

        owner = self

        class StartVoiceRunnable(PythonJavaClass):
            __javainterfaces__ = ['java/lang/Runnable']
            __javacontext__ = 'app'

            @java_method('()V')
            def run(self):
                owner._voice_runnable = None
                try:
                    current.startActivityForResult(intent, _REQUEST)
                except Exception as exc:
                    print('[Jarvis Mobile] native voice start error:', exc)
                    owner._native_voice_pending = False
                    Clock.schedule_once(
                        lambda _dt: owner.on_status(
                            'FALHA AO ABRIR VOZ NATIVA: ' + str(exc)[:80].upper()
                        ), 0
                    )
                    _native_listen(owner)

        self._voice_runnable = StartVoiceRunnable()
        self.on_status('ABRINDO TELA DE VOZ DO ANDROID…')
        current.runOnUiThread(self._voice_runnable)
    except Exception as exc:
        print('[Jarvis Mobile] native voice error:', exc)
        self._native_voice_pending = False
        self.on_status('VOZ NATIVA INDISPONÍVEL: ' + str(exc)[:80].upper())
        try:
            _native_listen(self)
        except Exception:
            pass


_Voice.listen = listen

# ---------- API nativa do Gemini ----------
import json

_Assistant = _online.OnlineAssistant
_Error = _online.OnlineAssistantError
_ask = _Assistant.ask


def ask(self, prompt, history=None):
    if 'generativelanguage.googleapis.com' not in self.endpoint:
        return _ask(self, prompt, history)
    if not self.api_key:
        raise _Error('A sessão da IA online foi encerrada. Conecte novamente.')
    question = ' '.join(str(prompt).split())
    if not question:
        raise _Error('Digite uma pergunta para a IA.')
    contents = []
    for item in (history or [])[-8:]:
        role = item.get('role')
        if role in ('user', 'assistant') and item.get('content'):
            contents.append({'role': 'model' if role == 'assistant' else 'user',
                             'parts': [{'text': str(item['content'])}]})
    contents.append({'role': 'user', 'parts': [{'text': question[:6000]}]})
    system = 'Você é o JARVIS, assistente pessoal do usuário. Responda em português do Brasil, com clareza e objetividade. Não afirme que executou ações sem uma ferramenta real que confirme a execução.'
    try:
        model = self.model.strip().removeprefix('models/')
        request = _online.Request(
            'https://generativelanguage.googleapis.com/v1beta/models/' + model + ':generateContent',
            data=json.dumps({'systemInstruction': {'parts': [{'text': system}]},
                             'contents': contents}).encode('utf-8'),
            headers={'x-goog-api-key': self.api_key, 'Content-Type': 'application/json'},
            method='POST',
        )
        with _online.urlopen(request, timeout=self.timeout) as response:
            data = json.loads(response.read(1000000).decode('utf-8'))
        parts = data['candidates'][0]['content']['parts']
        answer = ''.join(p.get('text', '') for p in parts if not p.get('thought')).strip()
    except _online.HTTPError as exc:
        raise _Error('O serviço de IA respondeu com erro HTTP %s.' % exc.code) from None
    except (OSError, TimeoutError):
        raise _Error('Não foi possível conectar à IA.') from None
    except (ValueError, KeyError, IndexError, TypeError):
        raise _Error('A resposta do serviço de IA veio em formato inesperado.') from None
    if not answer:
        raise _Error('A IA retornou uma resposta vazia.')
    return answer


_Assistant.ask = ask

# ---------- voz do Android ----------
import builtins
from jarvis_mobile import voice as _voice_module

_voice_init = _Voice.__init__
_voices = []


def voice_init(self, *args, **kwargs):
    _voice_init(self, *args, **kwargs)
    _voices.append(self)


_Voice.__init__ = voice_init


def voice_print(*args, **kwargs):
    builtins.print(*args, **kwargs)
    if args and 'TTS' in str(args[0]) and _voices:
        text = 'VOZ: ' + ' '.join(str(a) for a in args[1:])[:90]
        Clock.schedule_once(lambda _dt: _voices[-1].on_status(text), 0.5)


_voice_module.print = voice_print


def _say(self, phrase):
    try:
        try:
            result = self._tts.speak(phrase, 0, None, 'jarvis-mobile')
        except Exception:
            result = self._tts.speak(phrase, 0, None)
        if result == -1:
            self.on_status('VOZ: O ANDROID RECUSOU A FALA')
    except Exception as exc:
        self.on_status('VOZ (FALAR): ' + str(exc)[:90])


def speak(self, text):
    phrase = str(text or '').strip()[:3500]
    if not phrase or self._closed:
        return
    if self._paused:
        self._pending_speech = phrase
        return
    if self._tts is not None and self._tts_ready:
        _say(self, phrase)
        return
    self._pending_speech = phrase
    if self._tts is not None:
        return
    step = 'INICIAR'
    try:
        from jnius import PythonJavaClass, autoclass, java_method
        TextToSpeech = autoclass('android.speech.tts.TextToSpeech')
        Locale = autoclass('java.util.Locale')
        current = autoclass('org.kivy.android.PythonActivity').mActivity
        owner = self

        def ready(status):
            if owner._closed:
                return
            if status != 0:
                owner._tts = None
                owner.on_status('VOZ: MOTOR DE FALA NAO INICIOU (%s)' % status)
                return
            try:
                if owner._tts.setLanguage(Locale('pt', 'BR')) < 0:
                    owner.on_status('VOZ: INSTALE A VOZ EM PORTUGUES NO ANDROID')
            except Exception as exc:
                owner.on_status('VOZ (IDIOMA): ' + str(exc)[:90])
            owner._tts_ready = True
            pending, owner._pending_speech = owner._pending_speech, None
            if pending and not owner._paused:
                _say(owner, pending)

        class Listener(PythonJavaClass):
            __javainterfaces__ = ['android/speech/tts/TextToSpeech$OnInitListener']
            __javacontext__ = 'app'

            @java_method('(I)V')
            def onInit(self, status):
                Clock.schedule_once(lambda _dt: ready(status), 0.2)

        self._tts_listener = Listener()
        self._tts = TextToSpeech(current, self._tts_listener)
    except Exception as exc:
        self._tts = None
        self.on_status('VOZ (%s): %s' % (step, str(exc)[:90]))


def resume(self):
    if self._closed:
        return
    self._paused = False
    if self._pending_speech and self._tts is not None and self._tts_ready:
        pending, self._pending_speech = self._pending_speech, None
        _say(self, pending)


_Voice.speak = speak
_Voice.resume = resume

# ---------- anexos, câmera / OCR e copiar ----------
import base64, io, re, threading, wave, zipfile
from kivy.metrics import dp
_FILE, _PHOTO, _photo = 4712, 4713, [None]


def _gemini(key, model, body, timeout):
    req = _online.Request('https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent' % model,
                          data=json.dumps(body).encode(), method='POST',
                          headers={'x-goog-api-key': key, 'Content-Type': 'application/json'})
    with _online.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())['candidates'][0]['content']['parts']


def _activity():
    from jnius import autoclass
    return autoclass('org.kivy.android.PythonActivity').mActivity


def analyze(app, uri):
    assistant = app.online_assistant
    if assistant is None or 'googleapis' not in assistant.endpoint:
        return app._status('CONECTE O GEMINI (BOTÃO AI) E ANEXE DE NOVO')
    if app.online_busy:
        return app._status('AGUARDE A CONSULTA ATUAL')
    question = app.entry.text.strip() or 'Transcreva fielmente todo o texto deste documento ou imagem (OCR). Depois faça um resumo curto.'
    app.entry.text = ''
    app.online_busy = True
    app.online_generation += 1
    generation = app.online_generation
    app._status('LENDO O ARQUIVO…')
    resolver = _activity().getContentResolver()

    def done(**result):
        Clock.schedule_once(lambda _dt: app._finish_online(generation, question[:80], **result))

    def work():
        try:
            mime = str(resolver.getType(uri) or '')
            with os.fdopen(resolver.openFileDescriptor(uri, 'r').detachFd(), 'rb') as f:
                data = f.read(14000001)
            if len(data) > 14000000:
                return done(error='Arquivo grande demais (máximo 14 MB).')
            if 'wordprocessingml' in mime:
                xml = zipfile.ZipFile(io.BytesIO(data)).read('word/document.xml').decode('utf-8')
                part = {'text': re.sub('<[^>]+>', '', xml.replace('</w:p>', '\n'))}
            elif mime.startswith('text/'):
                part = {'text': data.decode('utf-8', 'replace')}
            elif mime.startswith('image/') or mime == 'application/pdf':
                part = {'inlineData': {'mimeType': mime, 'data': base64.b64encode(data).decode()}}
            else:
                return done(error='Formato não suportado. Use foto, PDF, DOCX ou TXT.')
            parts = _gemini(assistant.api_key, assistant.model,
                            {'contents': [{'role': 'user', 'parts': [{'text': question}, part]}]}, 90)
            done(answer=''.join(p.get('text', '') for p in parts).strip() or 'Não encontrei texto.')
        except Exception as exc:
            done(error='Falha ao ler o arquivo: ' + str(exc)[:150])

    threading.Thread(target=work, daemon=True).start()


def pick(app, camera):
    try:
        from jnius import autoclass, cast
        from android import activity
        Intent = autoclass('android.content.Intent')
        current = _activity()
        if not getattr(app, '_files_bound', False):
            def result(request, code, data):
                if request not in (_FILE, _PHOTO) or code != -1:
                    return
                uri = _photo[0] if request == _PHOTO else data.getData()
                Clock.schedule_once(lambda _dt: analyze(app, uri), 0.5)

            activity.bind(on_activity_result=result)
            app._files_bound = True
        if camera:
            values = autoclass('android.content.ContentValues')()
            values.put('mime_type', 'image/jpeg')
            media = autoclass('android.provider.MediaStore$Images$Media')
            _photo[0] = current.getContentResolver().insert(media.EXTERNAL_CONTENT_URI, values)
            intent = Intent('android.media.action.IMAGE_CAPTURE')
            intent.putExtra('output', cast('android.os.Parcelable', _photo[0]))
            intent.addFlags(3)
            current.startActivityForResult(intent, _PHOTO)
        else:
            intent = Intent('android.intent.action.OPEN_DOCUMENT')
            intent.addCategory('android.intent.category.OPENABLE')
            intent.setType('*/*')
            current.startActivityForResult(intent, _FILE)
    except Exception as exc:
        app._status('ERRO AO ABRIR: ' + str(exc)[:80])


def copy(app):
    from kivy.core.clipboard import Clipboard
    Clipboard.copy(app.response_label.text)
    app._status('RESPOSTA COPIADA')


_build_base = _App.build


def build_with_tools(self):
    root = _build_base(self)
    panel = self.entry.parent
    row = _app['BoxLayout'](size_hint_y=None, height=dp(40), spacing=dp(8))
    for text, action in (('ANEXAR', lambda _: pick(self, False)),
                         ('CÂMERA / OCR', lambda _: pick(self, True)),
                         ('COPIAR', lambda _: copy(self))):
        button = _app['GlassButton'](text=text, font_size='12sp')
        button.bind(on_release=action)
        row.add_widget(button)
    panel.add_widget(row)
    panel.height += dp(48)
    return root


_App.build = build_with_tools

# ---------- voz natural e modo conversa ----------
_android_speak, _player, _turn = _Voice.speak, [None], [0]
_apps = []
_start = _App.on_start


def on_start(self):
    _apps.append(self)
    return _start(self)


_App.on_start = on_start


def stop_audio():
    _turn[0] += 1
    if _player[0] is not None:
        _player[0].release()
        _player[0] = None


def natural_speak(self, text):
    phrase = str(text or '').strip()
    if len(phrase) > 600:
        phrase = 'Pronto. A resposta completa está na tela.'
    assistant = _apps[0].online_assistant if _apps else None
    stop_audio()
    if not phrase or assistant is None or 'googleapis' not in assistant.endpoint:
        _android_speak(self, phrase)
        return listen_after(self, len(phrase) * 0.08)
    turn, path = _turn[0], os.path.join(_apps[0].user_data_dir, 'fala.wav')

    def play(_dt):
        if turn != _turn[0] or self._closed:
            return
        try:
            from jnius import autoclass
            _player[0] = autoclass('android.media.MediaPlayer')()
            _player[0].setDataSource(path)
            _player[0].prepare()
            _player[0].start()
            listen_after(self, _player[0].getDuration() / 1000)
        except Exception:
            _android_speak(self, phrase)
            listen_after(self, len(phrase) * 0.08)

    def work():
        try:
            parts = _gemini(assistant.api_key, 'gemini-3.8-flash-lite-tts',
                            {'contents': [{'parts': [{'text': phrase}]}], 'generationConfig': {
                                'responseModalities': ['AUDIO'],
                                'speechConfig': {'voiceConfig': {'prebuiltVoiceConfig': {'voiceName': 'Charon'}}}}},
                            30)
            audio = base64.b64decode(parts[0]['inlineData']['data'])
            if audio[:4] == b'RIFF':
                with open(path, 'wb') as f:
                    f.write(audio)
            else:
                with wave.open(path, 'wb') as w:
                    w.setnchannels(1)
                    w.setsampwidth(2)
                    w.setframerate(24000)
                    w.writeframes(audio)
            Clock.schedule_once(play)
        except Exception as exc:
            print('[Jarvis Mobile] natural voice:', exc)
            Clock.schedule_once(lambda _dt: turn == _turn[0] and (_android_speak(self, phrase), listen_after(self, len(phrase) * 0.08)))

    threading.Thread(target=work, daemon=True).start()


_Voice.speak = natural_speak

_pause = _Voice.pause


def pause(self):
    stop_audio()
    self._native_voice_pending = False
    _pause(self)


_Voice.pause = pause

_talk = [False]


def _key_file():
    try:
        folder = str(_activity().getNoBackupFilesDir().getAbsolutePath())
    except Exception:
        folder = _apps[0].user_data_dir
    return os.path.join(folder, 'ia.json')


def _history_file(app):
    return os.path.join(app.user_data_dir, 'historico.json')


def _write(path, value):
    try:
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(value, f)
    except OSError as exc:
        print('[Jarvis Mobile] save:', exc)


def _read(path):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


_on_start = _App.on_start


def on_start_saved(self):
    result = _on_start(self)
    self.online_history = _read(_history_file(self)) or []
    saved = _read(_key_file())
    if saved:
        try:
            self.online_assistant = _online.OnlineAssistant(saved['endpoint'], saved['model'], saved['key'])
            self.online_endpoint, self.online_model = saved['endpoint'], saved['model']
            self.online_provider = saved['provider']
            self.online_button.text = 'IA •'
            self._status('IA RECONECTADA')
        except Exception as exc:
            print('[Jarvis Mobile] restore:', exc)
    return result


_App.on_start = on_start_saved

_status_base = _App._status


def _status(self, value):
    a = getattr(self, 'online_assistant', None)
    if 'ONLINE •' in value and a is not None:
        _write(_key_file(), {'endpoint': a.endpoint, 'model': a.model, 'key': a.api_key,
                             'provider': self.online_provider})
    if 'NENHUMA FALA' in value or 'INDISPONÍVEL' in value:
        _talk[0] = False
    return _status_base(self, value)


_App._status = _status

_finish_base = _App._finish_online


def _finish_saved(self, *args, **kwargs):
    result = _finish_base(self, *args, **kwargs)
    _write(_history_file(self), self.online_history)
    if kwargs.get('error'):
        _talk[0] = False
    return result


_App._finish_online = _finish_saved

_send_base = _App._send


def _send(self):
    command = self.entry.text.strip().casefold().rstrip('.!')
    if command in ('limpar conversa', 'esquecer chave'):
        self.entry.text = ''
        if command == 'limpar conversa':
            self.online_history = []
            _write(_history_file(self), [])
        else:
            if os.path.exists(_key_file()):
                os.remove(_key_file())
            if self.online_assistant is not None:
                self.online_assistant.close()
            self.online_assistant = None
            self.online_button.text = 'AI'
        return self._status('FEITO: ' + command.upper())
    if command in ('parar', 'tchau', 'encerrar conversa'):
        self.entry.text = ''
        _talk[0] = False
        stop_audio()
        return self._status('CONVERSA ENCERRADA')
    return _send_base(self)


_App._send = _send


def listen_after(voice, seconds):
    turn = _turn[0]

    def reopen(_dt):
        if _talk[0] and turn == _turn[0] and not voice._paused:
            voice.listen()

    if _talk[0]:
        Clock.schedule_once(reopen, seconds + 0.8)


def toggle_talk(app, button):
    _talk[0] = not _talk[0]
    button.text = 'CONVERSA •' if _talk[0] else 'CONVERSA'
    if _talk[0]:
        app.voice.listen()
    else:
        stop_audio()


_build_tools = _App.build


def build_talk(self):
    root = _build_tools(self)
    row = self.entry.parent.children[0]
    button = _app['GlassButton'](text='CONVERSA', font_size='11sp')
    button.bind(on_release=lambda _: toggle_talk(self, button))
    row.add_widget(button)
    for item in row.children:
        item.font_size = '11sp'
        if 'OCR' in item.text:
            item.text = 'CÂMERA'
    Clock.schedule_interval(lambda _dt: setattr(button, 'text', 'CONVERSA •' if _talk[0] else 'CONVERSA'), 1)
    return root


_App.build = build_talk
