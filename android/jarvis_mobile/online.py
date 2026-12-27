from __future__ import annotations

import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen
import ssl

try:
    import certifi
except ImportError:  # Host-side tests may use the system trust store.
    certifi = None


class OnlineAssistantError(RuntimeError):
    """Safe, user-facing error from the optional online assistant."""


class OnlineAssistant:
    """OpenAI-compatible HTTPS chat client; credentials are memory-only."""

    DEFAULT_ENDPOINT = "https://api.openai.com/v1/chat/completions"
    MAX_MESSAGE_CHARS = 6000

    def __init__(self, endpoint: str, model: str, api_key: str, timeout: float = 25.0):
        self.endpoint = (endpoint or "").strip()
        self.model = (model or "").strip()
        self.api_key = (api_key or "").strip()
        self.timeout = max(5.0, min(float(timeout), 45.0))
        self._validate()

    def _validate(self):
        parsed = urlparse(self.endpoint)
        if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
            raise OnlineAssistantError("Use um endereço HTTPS válido para o serviço de IA.")
        if not self.model:
            raise OnlineAssistantError("Informe o modelo de IA.")
        if not self.api_key:
            raise OnlineAssistantError("Informe a chave de API para ativar a IA online.")
        if len(self.api_key) > 4096:
            raise OnlineAssistantError("A chave de API informada é inválida.")

    def close(self):
        """Erase the session credential when the mobile app disconnects."""
        self.api_key = ""

    def ask(self, prompt: str, history: list[dict] | None = None, tool_executor=None) -> str:
        if not self.api_key:
            raise OnlineAssistantError("A sessão da IA online foi encerrada. Conecte novamente.")
        question = " ".join(str(prompt or "").split())
        if not question:
            raise OnlineAssistantError("Digite uma pergunta para a IA.")
        if len(question) > self.MAX_MESSAGE_CHARS:
            raise OnlineAssistantError("A pergunta é muito longa. Reduza o texto e tente novamente.")

        system_prompt = (
            "Você é o JARVIS, assistente pessoal do usuário. Responda em português do Brasil, "
            "com clareza e objetividade. Você dispõe de ferramentas para executar ações permitidas "
            "no Android. Quando o usuário pedir uma ação compatível, chame a ferramenta adequada; "
            "não diga que não consegue controlar o aparelho se houver ferramenta disponível. "
            "Só afirme que uma ação foi concluída depois de receber o resultado da ferramenta. "
            "Nunca invente ferramentas, permissões ou resultados. Para ações não disponíveis, "
            "explique honestamente o limite e ofereça uma alternativa."
        )
        messages = [{"role": "system", "content": system_prompt}]
        for item in (history or [])[-8:]:
            if not isinstance(item, dict) or item.get("role") not in {"user", "assistant"}:
                continue
            value = " ".join(str(item.get("content", "")).split())
            if value and len(value) <= self.MAX_MESSAGE_CHARS:
                messages.append({"role": item["role"], "content": value})
        messages.append({"role": "user", "content": question})

        tools = [
            {"type": "function", "function": {
                "name": "open_android_app",
                "description": "Abre um aplicativo instalado que esteja na lista permitida do Jarvis.",
                "parameters": {"type": "object", "properties": {
                    "app": {"type": "string", "enum": ["WhatsApp", "YouTube", "Chrome", "Câmera", "Telefone", "Mensagens", "Configurações"]}
                }, "required": ["app"], "additionalProperties": False}
            }},
            {"type": "function", "function": {
                "name": "open_android_settings",
                "description": "Abre um painel de configurações do Android.",
                "parameters": {"type": "object", "properties": {
                    "section": {"type": "string", "enum": ["Wi-Fi", "Bluetooth", "Tela", "Som", "Bateria"]}
                }, "required": ["section"], "additionalProperties": False}
            }},
            {"type": "function", "function": {
                "name": "get_battery_level",
                "description": "Consulta a porcentagem atual da bateria do celular.",
                "parameters": {"type": "object", "properties": {}, "additionalProperties": False}
            }},
            {"type": "function", "function": {
                "name": "create_task",
                "description": "Salva uma tarefa no armazenamento local do Jarvis.",
                "parameters": {"type": "object", "properties": {
                    "description": {"type": "string", "minLength": 1, "maxLength": 300}
                }, "required": ["description"], "additionalProperties": False}
            }},
            {"type": "function", "function": {
                "name": "list_tasks",
                "description": "Lista as tarefas pendentes salvas no celular.",
                "parameters": {"type": "object", "properties": {}, "additionalProperties": False}
            }},
            {"type": "function", "function": {
                "name": "save_note",
                "description": "Salva uma anotação na memória local do Jarvis.",
                "parameters": {"type": "object", "properties": {
                    "content": {"type": "string", "minLength": 1, "maxLength": 1000}
                }, "required": ["content"], "additionalProperties": False}
            }},
            {"type": "function", "function": {
                "name": "list_reminders",
                "description": "Lista os lembretes ativos salvos no celular.",
                "parameters": {"type": "object", "properties": {}, "additionalProperties": False}
            }}
        ] if tool_executor is not None else None

        for _round in range(4):
            body_data = {
                "model": self.model,
                "messages": messages,
                "temperature": 0.2,
            }
            if tools:
                body_data["tools"] = tools
                body_data["tool_choice"] = "auto"
            request = Request(
                self.endpoint,
                data=json.dumps(body_data).encode("utf-8"),
                headers={
                    "Authorization": "Bearer " + self.api_key,
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                method="POST",
            )
            try:
                tls_context = ssl.create_default_context(
                    cafile=certifi.where() if certifi is not None else None
                )
                with urlopen(request, timeout=self.timeout, context=tls_context) as response:
                    payload = json.loads(response.read(1_000_000).decode("utf-8"))
            except HTTPError as exc:
                detail = ""
                try:
                    error_payload = json.loads(exc.read(4096).decode("utf-8"))
                    detail = str(error_payload.get("error", {}).get("message", "")).strip()
                except (ValueError, UnicodeDecodeError, AttributeError, TypeError):
                    pass
                detail = " ".join(detail.split())[:240]
                suffix = f" Detalhe: {detail}" if detail else ""
                if exc.code in (401, 403):
                    raise OnlineAssistantError(f"A API recusou a chave de API ou a permissão (HTTP {exc.code}).{suffix}") from None
                if exc.code == 404:
                    raise OnlineAssistantError(f"Endpoint ou modelo não encontrado (HTTP 404). Confira o modelo selecionado.{suffix}") from None
                if exc.code == 429:
                    raise OnlineAssistantError(f"Limite de uso da API atingido (HTTP 429).{suffix}") from None
                raise OnlineAssistantError(f"A API respondeu com erro HTTP {exc.code}.{suffix}") from None
            except ssl.SSLCertVerificationError as exc:
                reason = getattr(exc, "verify_message", "") or str(exc)
                reason = " ".join(reason.split())[:180]
                suffix = f" Detalhe: {reason}" if reason else ""
                raise OnlineAssistantError("O Android não confiou no certificado HTTPS do servidor." + suffix) from None
            except URLError as exc:
                reason = getattr(exc, "reason", None)
                if isinstance(reason, ssl.SSLCertVerificationError):
                    detail = getattr(reason, "verify_message", "") or str(reason)
                    detail = " ".join(str(detail).split())[:180]
                    suffix = f" Detalhe: {detail}" if detail else ""
                    raise OnlineAssistantError("Falha de certificado SSL/TLS ao conectar à IA." + suffix) from None
                if isinstance(reason, ssl.SSLError):
                    detail = " ".join(str(reason).split())[:180]
                    suffix = f" Detalhe: {detail}" if detail else ""
                    raise OnlineAssistantError("Falha na negociação SSL/TLS." + suffix) from None
                raise OnlineAssistantError("Não foi possível conectar à IA. Verifique internet, data e hora do Android.") from None
            except (TimeoutError, OSError):
                raise OnlineAssistantError("Não foi possível conectar à IA. Verifique internet e data/hora do Android.") from None
            except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
                raise OnlineAssistantError("O serviço de IA retornou uma resposta inválida.") from None

            try:
                message = payload["choices"][0]["message"]
            except (KeyError, IndexError, TypeError):
                raise OnlineAssistantError("A resposta do serviço de IA veio em formato inesperado.") from None
            calls = message.get("tool_calls") or []
            if calls:
                if tool_executor is None:
                    raise OnlineAssistantError("O provedor solicitou uma ação, mas o executor Android não está disponível.")
                messages.append(message)
                for call in calls:
                    try:
                        function = call["function"]
                        name = str(function["name"])
                        arguments = json.loads(function.get("arguments") or "{}")
                        if not isinstance(arguments, dict):
                            raise ValueError("argumentos inválidos")
                        result = tool_executor(name, arguments)
                        result_text = str(result)[:1200]
                    except Exception:
                        result_text = "Ação recusada: ferramenta desconhecida ou argumentos inválidos."
                    messages.append({
                        "role": "tool",
                        "tool_call_id": str(call.get("id", "")),
                        "content": result_text,
                    })
                continue
            answer = message.get("content")
            if not isinstance(answer, str) or not answer.strip():
                raise OnlineAssistantError("A IA retornou uma resposta vazia.")
            return answer.strip()

        raise OnlineAssistantError("A IA excedeu o limite de etapas de ações nesta solicitação.")
