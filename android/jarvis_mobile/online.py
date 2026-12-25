from __future__ import annotations

import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen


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

    def ask(self, prompt: str, history: list[dict] | None = None) -> str:
        if not self.api_key:
            raise OnlineAssistantError("A sessão da IA online foi encerrada. Conecte novamente.")
        question = " ".join(str(prompt or "").split())
        if not question:
            raise OnlineAssistantError("Digite uma pergunta para a IA.")
        if len(question) > self.MAX_MESSAGE_CHARS:
            raise OnlineAssistantError("A pergunta é muito longa. Reduza o texto e tente novamente.")

        messages = [{
            "role": "system",
            "content": (
                "Você é o JARVIS, assistente pessoal do usuário. Responda em português do Brasil, "
                "com clareza e objetividade. Não afirme que executou ações no aparelho ou no PC "
                "sem uma ferramenta real que confirme a execução."
            ),
        }]
        for item in (history or [])[-8:]:
            if not isinstance(item, dict) or item.get("role") not in {"user", "assistant"}:
                continue
            value = " ".join(str(item.get("content", "")).split())
            if value and len(value) <= self.MAX_MESSAGE_CHARS:
                messages.append({"role": item["role"], "content": value})
        messages.append({"role": "user", "content": question})

        body = json.dumps({
            "model": self.model,
            "messages": messages,
            "temperature": 0.4,
        }).encode("utf-8")
        request = Request(
            self.endpoint,
            data=body,
            headers={
                "Authorization": "Bearer " + self.api_key,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read(1_000_000).decode("utf-8"))
        except HTTPError as exc:
            # Do not expose response bodies: providers may echo sensitive request data.
            if exc.code in (401, 403):
                raise OnlineAssistantError("A chave de API foi recusada. Confira a configuração.") from None
            if exc.code == 429:
                raise OnlineAssistantError("O serviço de IA atingiu o limite de uso. Tente mais tarde.") from None
            raise OnlineAssistantError(f"O serviço de IA respondeu com erro HTTP {exc.code}.") from None
        except (URLError, TimeoutError, OSError):
            raise OnlineAssistantError("Não foi possível conectar à IA. Verifique a internet e tente novamente.") from None
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
            raise OnlineAssistantError("O serviço de IA retornou uma resposta inválida.") from None

        try:
            answer = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise OnlineAssistantError("A resposta do serviço de IA veio em formato inesperado.") from None
        if not isinstance(answer, str) or not answer.strip():
            raise OnlineAssistantError("A IA retornou uma resposta vazia.")
        return answer.strip()
