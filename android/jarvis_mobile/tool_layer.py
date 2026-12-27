"""Ferramentas do Gemini sobre os recursos do app (importado depois de extras)."""
import sys
import threading

from kivy.clock import Clock
from jarvis_mobile import extras, tools
from jarvis_mobile.device_actions import AndroidDeviceActions

_app = vars(sys.modules["__main__"])
_base = vars(extras)
_App = _app["JarvisMobileApp"]
_Assistant = extras._Assistant
_Error = extras._Error
_executor = None

_SISTEMA = (
    "Você é o JARVIS, assistente pessoal do usuário. Responda em português do Brasil, com clareza e "
    "objetividade. Use as ferramentas somente quando a última mensagem do usuário pedir a ação. "
    "Se a ação não existir entre as ferramentas, diga que não está disponível. "
    "Nunca afirme que executou algo sem chamar a ferramenta."
)


def _na_tela(funcao):
    """Executa na thread principal do Kivy e espera o resultado."""
    if threading.current_thread() is threading.main_thread():
        return funcao()
    pronto, caixa = threading.Event(), []

    def rodar(_dt):
        try:
            caixa.append(funcao())
        finally:
            pronto.set()

    evento = Clock.schedule_once(rodar, 0)
    if not pronto.wait(15) or not caixa:
        evento.cancel()
        raise _Error("Não consegui executar a ação. Deixe o Jarvis aberto e tente de novo.")
    return caixa[0]


_ask_anterior = _Assistant.ask


def _ask(self, prompt, history=None):
    if "generativelanguage.googleapis.com" not in self.endpoint or _executor is None:
        return _ask_anterior(self, prompt, history)
    if not self.api_key:
        raise _Error("A sessão da IA online foi encerrada. Conecte novamente.")
    pergunta = " ".join(str(prompt).split())[:6000]
    if not pergunta:
        raise _Error("Digite uma pergunta para a IA.")
    conteudo = [
        {"role": "model" if m.get("role") == "assistant" else "user",
         "parts": [{"text": str(m.get("content", ""))[:6000]}]}
        for m in (history or [])[-8:]
        if m.get("role") in ("user", "assistant") and m.get("content")
    ]
    conteudo.append({"role": "user", "parts": [{"text": pergunta}]})
    corpo = {
        "systemInstruction": {"parts": [{"text": _SISTEMA}]},
        "contents": conteudo,
        "tools": [{"functionDeclarations": tools.declaracoes()}],
    }
    try:
        partes = _base["_gemini"](self.api_key, self.model.strip().removeprefix("models/"), corpo, 45)
        chamadas = [p["functionCall"] for p in partes if "functionCall" in p]
        texto = "".join(p.get("text", "") for p in partes if not p.get("thought")).strip()
    except _base["_online"].HTTPError as exc:
        raise _Error("O serviço de IA respondeu com erro HTTP %s." % exc.code) from exc
    except (OSError, TimeoutError) as exc:
        raise _Error("Não foi possível conectar à IA.") from exc
    except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
        raise _Error("A resposta do serviço de IA veio em formato inesperado.") from exc
    if not self.api_key:  # conversa apagada durante a consulta
        raise _Error("A sessão da IA online foi encerrada. Conecte novamente.")
    if chamadas:
        return _na_tela(lambda: _executor.executar_lote(chamadas))
    if not texto:
        raise _Error("A IA retornou uma resposta vazia.")
    return texto


_Assistant.ask = _ask


def _acao_local(self, command):
    pedido = tools.comando_local(str(command))
    if pedido is None or _executor is None:
        return None
    return _executor.executar(*pedido)


AndroidDeviceActions.handle = _acao_local

_finish_anterior = _App._finish_online


def _finish_online(self, generation, command, answer=None, error=None):
    atual = generation == self.online_generation
    _finish_anterior(self, generation, command, answer=answer, error=error)
    if atual and isinstance(answer, tools.Privado) and self.online_history:
        self.online_history[-1]["content"] = "(dados locais exibidos ao usuário)"
        _base["_write"](_base["_history_file"](self), self.online_history)


_App._finish_online = _finish_online

_build_anterior = _App.build


def _build(self):
    global _executor
    root = _build_anterior(self)
    _executor = tools.Executor(self.engine)
    return root


_App.build = _build
